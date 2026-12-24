import { computed, readonly, ref } from 'vue'
import { type ListResponse, apiClient } from '../api/client'
import { authStore } from '../auth/store'

/**
 * Approvals inbox v1 (UX-AUDIT §6.1, S-07 v1): items awaiting a decision the caller may take,
 * composed client-side from existing list endpoints. Permission-gated per kind (G1), excludes
 * the caller's own submissions (G2 separation of duties) and never infers approve rights from
 * platform-admin status (G4).
 */

export type ApprovalKind = 'scenario' | 'definition' | 'run'

export interface ApprovalItem {
  key: string
  kind: ApprovalKind
  title: string
  subtitle: string
  to: string
  since: string
}

interface ScenarioRow {
  id: string
  title: string
  owner: string
  created_by: string
  version: number
  updated_at: string
}

interface DefinitionRow {
  id: string
  definition_id: string
  display_name: string
  version: string
  author: string
  submitted_by: string | null
  created_at: string
}

interface RunRow {
  id: string
  state: string
  requested_by: string
  approval_required_roles: string[]
  approvals: unknown[]
  test_case: { test_case_id?: string }
  created_at: string
}

const items = ref<ApprovalItem[]>([])
const loading = ref(false)
const loadedAt = ref<number | null>(null)
let inflight: Promise<void> | null = null

function me(): string | null {
  return authStore.state.user?.id ?? null
}

async function safeList<T>(path: string, query: Record<string, string | number>): Promise<T[]> {
  try {
    const res = await apiClient.get<ListResponse<T>>(path, query, { skipAuthRedirect: true })
    return Array.isArray(res?.items) ? res.items : []
  } catch {
    return []
  }
}

async function load(): Promise<void> {
  const self = me()
  const next: ApprovalItem[] = []
  const jobs: Promise<void>[] = []
  if (authStore.hasPermission('topology.approve')) {
    jobs.push(
      safeList<ScenarioRow>('/scenarios', { status: 'in_review', limit: 25 }).then((rows) => {
        for (const row of rows) {
          if (self && (row.owner === self || row.created_by === self)) continue
          next.push({
            key: `scenario:${row.id}`,
            kind: 'scenario',
            title: `${row.title} · version ${row.version}`,
            subtitle: 'Scenario · in review',
            to: `/scenarios/${encodeURIComponent(row.id)}`,
            since: row.updated_at,
          })
        }
      }),
    )
  }
  if (authStore.hasPermission('definition.approve')) {
    jobs.push(
      safeList<DefinitionRow>('/definitions', { status: 'in_review', limit: 25 }).then((rows) => {
        for (const row of rows) {
          if (self && (row.author === self || row.submitted_by === self)) continue
          next.push({
            key: `definition:${row.id}`,
            kind: 'definition',
            title: `${row.display_name || row.definition_id} ${row.version}`,
            subtitle: 'Node definition · in review',
            to: '/admin/definitions',
            since: row.created_at,
          })
        }
      }),
    )
  }
  if (authStore.hasPermission('run.approve')) {
    jobs.push(
      safeList<RunRow>('/runs', { state: 'draft', limit: 25 }).then((rows) => {
        for (const row of rows) {
          if (self && row.requested_by === self) continue
          if ((row.approval_required_roles?.length ?? 0) === 0) continue
          next.push({
            key: `run:${row.id}`,
            kind: 'run',
            title: row.test_case?.test_case_id ? `Run of ${row.test_case.test_case_id}` : row.id,
            subtitle: `Run manifest · ${row.approvals?.length ?? 0} of ${row.approval_required_roles.length} approvals`,
            to: `/operations/runs/${encodeURIComponent(row.id)}`,
            since: row.created_at,
          })
        }
      }),
    )
  }
  await Promise.all(jobs)
  next.sort((a, b) => (a.since < b.since ? 1 : a.since > b.since ? -1 : a.key.localeCompare(b.key)))
  items.value = next
  loadedAt.value = Date.now()
}

export function refreshApprovals(): Promise<void> {
  if (!authStore.isAuthenticated.value) {
    items.value = []
    return Promise.resolve()
  }
  if (inflight) return inflight
  loading.value = true
  inflight = load().finally(() => {
    loading.value = false
    inflight = null
  })
  return inflight
}

export function resetApprovals(): void {
  items.value = []
  loadedAt.value = null
}

export const canSeeApprovals = computed(() =>
  authStore.hasPermissions(['topology.approve', 'definition.approve', 'run.approve'], 'any'),
)

export function useApprovals() {
  return {
    items: readonly(items),
    count: computed(() => items.value.length),
    loading: readonly(loading),
    loadedAt: readonly(loadedAt),
    refresh: refreshApprovals,
    canSee: canSeeApprovals,
  }
}
