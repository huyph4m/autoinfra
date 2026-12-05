import {
  computed,
  getCurrentScope,
  onScopeDispose,
  ref,
  watch,
  type ComputedRef,
  type Ref,
} from 'vue'
import {
  ApiError,
  type ApiClient,
  type AuthStore,
  type EventSourceFactory,
  type LiveStreamControls,
  apiClient,
  useAuth,
  useLiveStream,
} from '../../shell'
import {
  DASHBOARD_STREAM_PATH,
  fetchAttentionInstances,
  fetchDashboardSummary,
} from './api'
import { createDashboardEventSourceFactory } from './sseClient'
import {
  DASHBOARD_STREAM_EVENT_TYPES,
  type DashboardEventView,
  type DashboardInstancePreview,
  type DashboardSummaryView,
  type OwnerInstanceRow,
  type StateInstanceRow,
} from './types'

export type DashboardDrawerKind = 'vpn' | 'users' | null

export interface UseDashboardStateOptions {
  client?: ApiClient
  auth?: AuthStore
  initialTenantFilter?: string
  createEventSource?: EventSourceFactory
  autoStart?: boolean
  streamReconnectMs?: number
  fetchInstancePreviews?: boolean
}

export interface DashboardState {
  summary: Ref<DashboardSummaryView | null>
  loading: Ref<boolean>
  refreshing: Ref<boolean>
  error: Ref<ApiError | Error | null>
  selectedTenant: Ref<string>
  showTenantFilter: ComputedRef<boolean>
  availableTenants: ComputedRef<string[]>
  isBrandNewEmpty: ComputedRef<boolean>
  expiringInstances: Ref<DashboardInstancePreview[]>
  failedInstances: Ref<DashboardInstancePreview[]>
  ownerInstanceRows: ComputedRef<OwnerInstanceRow[]>
  stateInstanceRows: ComputedRef<StateInstanceRow[]>
  activeDrawer: Ref<DashboardDrawerKind>
  lastStreamEvent: Ref<DashboardEventView | null>
  stream: LiveStreamControls<DashboardEventView>
  loadSummary: (opts?: { silent?: boolean }) => Promise<void>
  setTenantFilter: (tenant: string) => Promise<void>
  openDrawer: (kind: Exclude<DashboardDrawerKind, null>) => void
  closeDrawer: () => void
  stop: () => void
}

function normalizeTenantParam(raw: unknown): string {
  if (typeof raw !== 'string') return ''
  const trimmed = raw.trim()
  if (!trimmed || trimmed.length > 63 || !/^[a-z0-9][a-z0-9_-]*$/i.test(trimmed)) {
    return ''
  }
  return trimmed
}

export function useDashboardState(options: UseDashboardStateOptions = {}): DashboardState {
  const client = options.client ?? apiClient
  const auth = options.auth ?? useAuth()
  const fetchPreviews = options.fetchInstancePreviews ?? true

  const platformCapable = ref<boolean>(Boolean(auth.isPlatformAdmin.value))
  const initialFilter =
    auth.state.initialized && !auth.isPlatformAdmin.value
      ? ''
      : normalizeTenantParam(options.initialTenantFilter)

  const selectedTenant = ref<string>(initialFilter)
  const summary = ref<DashboardSummaryView | null>(null)
  const loading = ref<boolean>(false)
  const refreshing = ref<boolean>(false)
  const error = ref<ApiError | Error | null>(null)
  const expiringInstances = ref<DashboardInstancePreview[]>([])
  const failedInstances = ref<DashboardInstancePreview[]>([])
  const activeDrawer = ref<DashboardDrawerKind>(null)
  const lastStreamEvent = ref<DashboardEventView | null>(null)

  let inFlightCount = 0
  let queuedRefresh = false
  let disposed = false
  let requestVersion = 0

  const eventSourceFactory =
    options.createEventSource ??
    createDashboardEventSourceFactory({
      getActiveTenant: () => auth.state.activeTenant,
      onUnauthorized: () => auth.handleSessionExpired(),
    })

  const stream = useLiveStream<DashboardEventView>({
    path: DASHBOARD_STREAM_PATH,
    query: () => (selectedTenant.value ? { tenant: selectedTenant.value } : {}),
    eventTypes: DASHBOARD_STREAM_EVENT_TYPES,
    immediate: false,
    reconnectMs: options.streamReconnectMs ?? 900,
    maxReconnectMs: 5000,
    checkAuthOnError: false,
    createEventSource: eventSourceFactory,
    onEvent: (frame) => {
      if (disposed) return
      lastStreamEvent.value = frame.data
      void loadSummary({ silent: true })
    },
  })

  const showTenantFilter = computed<boolean>(() => {
    if (auth.isPlatformAdmin.value) return true
    return platformCapable.value
  })

  const availableTenants = computed<string[]>(() => summary.value?.scope.available_tenants ?? [])

  const isBrandNewEmpty = computed<boolean>(() => {
    const s = summary.value
    if (!s) return false
    return (
      s.scenarios.total === 0 &&
      s.instances.total === 0 &&
      s.instances.archived === 0
    )
  })

  const ownerInstanceRows = computed<OwnerInstanceRow[]>(() => {
    const byOwner = summary.value?.instances.by_owner ?? {}
    return Object.entries(byOwner)
      .map(([owner, count]) => ({ owner, count }))
      .sort((a, b) => b.count - a.count || a.owner.localeCompare(b.owner))
  })

  const stateInstanceRows = computed<StateInstanceRow[]>(() => {
    const byState = summary.value?.instances.by_state ?? {}
    return Object.entries(byState)
      .map(([state, count]) => ({ state, count }))
      .sort((a, b) => b.count - a.count || a.state.localeCompare(b.state))
  })

  async function refreshAttentionLists(
    nextSummary: DashboardSummaryView,
    version: number,
  ): Promise<void> {
    if (!fetchPreviews) return
    const canQueryTenantInstances =
      nextSummary.scope.mode === 'tenant' &&
      (!auth.state.activeTenant || nextSummary.scope.tenant === auth.state.activeTenant)

    if (!canQueryTenantInstances) {
      expiringInstances.value = []
      failedInstances.value = []
      return
    }

    const [expiring, failed] = await Promise.all([
      nextSummary.instances.expiring_within_24h > 0
        ? fetchAttentionInstances({ expiringWithinMinutes: 1440, limit: 10 }, client)
        : Promise.resolve([]),
      nextSummary.instances.failed > 0
        ? fetchAttentionInstances({ state: 'failed', limit: 10 }, client)
        : Promise.resolve([]),
    ])

    if (disposed || version !== requestVersion) return
    expiringInstances.value = expiring
    failedInstances.value = failed
  }

  async function loadSummary(opts: { silent?: boolean } = {}): Promise<void> {
    if (disposed) return
    if (inFlightCount > 0) {
      queuedRefresh = true
      return
    }

    inFlightCount += 1
    const myVersion = ++requestVersion
    const isInitial = summary.value === null && !opts.silent
    if (isInitial) {
      loading.value = true
    } else {
      refreshing.value = true
    }

    try {
      const effectiveFilter = showTenantFilter.value || !auth.state.initialized
        ? selectedTenant.value || null
        : null
      const res = await fetchDashboardSummary(effectiveFilter, client)
      if (disposed || myVersion !== requestVersion) return

      if (res.scope.mode === 'platform') {
        platformCapable.value = true
      } else if (!selectedTenant.value && !auth.isPlatformAdmin.value) {
        platformCapable.value = false
      }

      summary.value = res
      error.value = null

      const currentAfter =
        stream.lastEventId.value !== null && /^\d+$/.test(stream.lastEventId.value)
          ? Number(stream.lastEventId.value)
          : -1
      if (res.last_seq > currentAfter) {
        stream.lastEventId.value = String(res.last_seq)
      }

      if (stream.state.value === 'idle' || stream.state.value === 'closed') {
        stream.start()
      }

      await refreshAttentionLists(res, myVersion)
    } catch (err) {
      if (disposed || myVersion !== requestVersion) return
      error.value = err instanceof Error ? err : new Error(String(err))
    } finally {
      inFlightCount = Math.max(0, inFlightCount - 1)
      loading.value = false
      refreshing.value = false
      if (queuedRefresh && !disposed) {
        queuedRefresh = false
        void loadSummary({ silent: true })
      }
    }
  }

  async function setTenantFilter(tenant: string): Promise<void> {
    const normalized = normalizeTenantParam(tenant)
    if (normalized === selectedTenant.value && summary.value !== null) return
    selectedTenant.value = normalized
    stream.stop()
    stream.lastEventId.value = null
    await loadSummary()
  }

  function openDrawer(kind: Exclude<DashboardDrawerKind, null>) {
    activeDrawer.value = kind
  }

  function closeDrawer() {
    activeDrawer.value = null
  }

  function stop() {
    disposed = true
    stream.stop()
  }

  watch(
    () => auth.isPlatformAdmin.value,
    (isAdmin) => {
      if (isAdmin) {
        platformCapable.value = true
      } else if (!selectedTenant.value && summary.value?.scope.mode !== 'platform') {
        platformCapable.value = false
      }
    },
  )

  watch(
    () => auth.state.activeTenant,
    (nextTenant, prevTenant) => {
      if (disposed || nextTenant === prevTenant || summary.value === null) return
      stream.stop()
      stream.lastEventId.value = null
      void loadSummary()
    },
  )

  if (options.autoStart !== false) {
    void loadSummary()
  }

  if (getCurrentScope()) {
    onScopeDispose(stop)
  }

  return {
    summary,
    loading,
    refreshing,
    error,
    selectedTenant,
    showTenantFilter,
    availableTenants,
    isBrandNewEmpty,
    expiringInstances,
    failedInstances,
    ownerInstanceRows,
    stateInstanceRows,
    activeDrawer,
    lastStreamEvent,
    stream,
    loadSummary,
    setTenantFilter,
    openDrawer,
    closeDrawer,
    stop,
  }
}
