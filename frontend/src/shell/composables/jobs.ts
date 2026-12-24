import { computed, readonly, ref } from 'vue'
import { apiClient } from '../api/client'

/**
 * Jobs tray v1 (UX-AUDIT S-08, vCenter "Recent tasks"): every asynchronous job (`202` + JobView,
 * id `op_…`) started in this browser session, polled with `GET /jobs/{id}` until it finishes.
 * Persisted in sessionStorage; IDs and statuses only, never payloads or secrets.
 */

export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed'

export interface TrackedJob {
  id: string
  kind: string
  status: JobStatus
  subjectType: string
  subjectId: string
  errorCode: string | null
  createdAt: string
  updatedAt: string
}

const STORAGE_KEY = 'cyberrange.jobs'
const MAX_JOBS = 20
const POLL_MS = 3000

function load(): TrackedJob[] {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return []
    const raw = window.sessionStorage.getItem(STORAGE_KEY)
    const parsed = raw ? (JSON.parse(raw) as unknown) : []
    return Array.isArray(parsed) ? (parsed as TrackedJob[]).filter((j) => typeof j?.id === 'string') : []
  } catch {
    return []
  }
}

const jobs = ref<TrackedJob[]>(load())
let timer: ReturnType<typeof setInterval> | null = null

function persist(): void {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(jobs.value))
    }
  } catch {
    /* restricted storage */
  }
}

const STATUSES = new Set<JobStatus>(['queued', 'running', 'succeeded', 'failed'])

/** Recognise a JobView, either top-level or under `job` (e.g. `{instance, job}`). */
export function extractJob(payload: unknown): TrackedJob | null {
  if (!payload || typeof payload !== 'object') return null
  const record = payload as Record<string, unknown>
  const candidate = (record.job && typeof record.job === 'object' ? record.job : record) as Record<string, unknown>
  const { id, kind, status, subject_type: subjectType, subject_id: subjectId } = candidate
  if (
    typeof id !== 'string' ||
    !id.startsWith('op_') ||
    typeof kind !== 'string' ||
    typeof status !== 'string' ||
    !STATUSES.has(status as JobStatus) ||
    typeof subjectType !== 'string' ||
    typeof subjectId !== 'string'
  ) {
    return null
  }
  const error = candidate.error as { code?: unknown } | null | undefined
  return {
    id,
    kind,
    status: status as JobStatus,
    subjectType,
    subjectId,
    errorCode: error && typeof error.code === 'string' ? error.code : null,
    createdAt: typeof candidate.created_at === 'string' ? candidate.created_at : '',
    updatedAt: typeof candidate.updated_at === 'string' ? candidate.updated_at : '',
  }
}

export function trackJob(job: TrackedJob): void {
  const existing = jobs.value.filter((j) => j.id !== job.id)
  jobs.value = [job, ...existing].slice(0, MAX_JOBS)
  persist()
  ensurePolling()
}

const activeJobs = computed(() => jobs.value.filter((j) => j.status === 'queued' || j.status === 'running'))

async function pollOnce(): Promise<void> {
  const pending = activeJobs.value
  if (pending.length === 0) {
    stopPolling()
    return
  }
  for (const job of pending) {
    try {
      const fresh = extractJob(await apiClient.get(`/jobs/${encodeURIComponent(job.id)}`))
      if (fresh) {
        jobs.value = jobs.value.map((j) => (j.id === fresh.id ? fresh : j))
      }
    } catch {
      // A job that is gone or not visible any more stops being polled.
      jobs.value = jobs.value.map((j) => (j.id === job.id ? { ...j, status: 'failed', errorCode: j.errorCode ?? 'job_unavailable' } : j))
    }
  }
  persist()
}

function ensurePolling(): void {
  if (timer || typeof window === 'undefined' || activeJobs.value.length === 0) return
  timer = setInterval(() => void pollOnce(), POLL_MS)
}

function stopPolling(): void {
  if (timer) clearInterval(timer)
  timer = null
}

export function clearFinishedJobs(): void {
  jobs.value = jobs.value.filter((j) => j.status === 'queued' || j.status === 'running')
  persist()
}

let hooked = false
/** Observe mutating API responses for job envelopes (called once by the shell). */
export function installJobTracking(): void {
  if (hooked) return
  hooked = true
  apiClient.configure({
    onResponse: (method, _path, data) => {
      if (method === 'GET') return
      const job = extractJob(data)
      if (job) trackJob(job)
    },
  })
  ensurePolling()
}

export function useJobs() {
  return {
    jobs: readonly(jobs),
    activeJobs,
    trackJob,
    clearFinished: clearFinishedJobs,
  }
}
