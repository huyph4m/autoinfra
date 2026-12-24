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
  pushApiErrorToast,
  pushToast,
  useAuth,
  useLiveStream,
} from '../../shell'
import {
  VIRTUALIZATION_STREAM_PATH,
  fetchAllFilteredVms,
  fetchVirtualizationEvents,
  fetchVirtualizationHosts,
  fetchVirtualizationIssues,
  fetchVirtualizationPlatforms,
  fetchVirtualizationSummary,
  fetchVirtualizationTree,
  fetchVirtualizationUtilization,
  fetchVirtualizationVms,
  pollVirtualizationPlatform,
} from './api'
import {
  buildKitTreeNodes,
  buildVmsCsv,
  defaultExpandedTreeIds,
  describeActiveScope,
  findTreeAncestorIds,
  findTreeNodeById,
  mergePlatformCapacityItems,
  normalizeTenantQuery,
  parseTreeNodeScope,
  resolveEffectiveScope,
  triggerCsvDownload,
} from './formatters'
import { createVirtualizationEventSourceFactory } from './sseClient'
import {
  VIRTUALIZATION_STREAM_EVENT_TYPES,
  type AssetTreeNodeView,
  type CapacityPlatformItem,
  type EventLevel,
  type EventListResponse,
  type HostListResponse,
  type IssuesSummaryView,
  type ManagedFilter,
  type PlatformView,
  type UtilizationRange,
  type UtilizationView,
  type VirtualizationScopeFilter,
  type VirtualizationStreamEventView,
  type VirtualizationSummaryView,
  type VirtualizationUrlQueryState,
  type VmListResponse,
  type VmPowerState,
  type VmView,
} from './types'

export interface PlatformHostPageState {
  items: HostListResponse['items']
  total: number
  limit: number
  offset: number
  loading: boolean
  error: ApiError | Error | null
}

export interface UseVirtualizationStateOptions {
  client?: ApiClient
  auth?: AuthStore
  initialQuery?: Partial<VirtualizationUrlQueryState>
  createEventSource?: EventSourceFactory
  autoStart?: boolean
  streamReconnectMs?: number
  onCsvGenerated?: (filename: string, csv: string) => void
}

export interface VirtualizationState {
  // Viewer role & permissions
  isPlatformAdmin: ComputedRef<boolean>
  canManage: ComputedRef<boolean>
  canViewSettings: ComputedRef<boolean>
  canManageVirtualizationSettings: ComputedRef<boolean>

  // URL-synchronized filters
  selectedPlatformId: Ref<string>
  selectedNodeId: Ref<string>
  selectedRange: Ref<UtilizationRange>
  selectedPowerState: Ref<VmPowerState | ''>
  selectedTenant: Ref<string>
  includeInactiveVms: Ref<boolean>
  vmSearch: Ref<string>
  selectedManaged: Ref<ManagedFilter>
  urlQueryState: ComputedRef<VirtualizationUrlQueryState>

  // Tree state
  treeNodes: Ref<AssetTreeNodeView[]>
  expandedTreeIds: Ref<string[]>
  kitTreeNodes: ComputedRef<ReturnType<typeof buildKitTreeNodes>>
  hostVmsLoadingId: Ref<string | null>

  // Loaded data
  platforms: Ref<PlatformView[]>
  summary: Ref<VirtualizationSummaryView | null>
  capacityPlatforms: ComputedRef<CapacityPlatformItem[]>
  utilization: Ref<UtilizationView | null>
  issues: Ref<IssuesSummaryView | null>
  eventsPage: Ref<EventListResponse | null>
  vmsPage: Ref<VmListResponse | null>
  knownTenants: ComputedRef<string[]>

  // Computed scope & status helpers
  effectiveScope: ComputedRef<VirtualizationScopeFilter>
  activeScopeLabel: ComputedRef<string>
  isSimulatedScope: ComputedRef<boolean>
  simulatedScope: ComputedRef<'none' | 'all' | 'mixed'>
  degradedPlatforms: ComputedRef<CapacityPlatformItem[]>

  // Table & panel pagination / sub-filters
  vmSort: Ref<string>
  vmLimit: Ref<number>
  vmOffset: Ref<number>
  vmsLoading: Ref<boolean>
  exportingCsv: Ref<boolean>

  eventSearch: Ref<string>
  eventLevel: Ref<EventLevel | ''>
  eventLimit: Ref<number>
  eventOffset: Ref<number>
  eventsLoading: Ref<boolean>

  expandedIssueCodes: Ref<string[]>
  expandedHostPlatforms: Ref<string[]>
  hostPagesByPlatform: Ref<Record<string, PlatformHostPageState>>

  // Top-level loading / poll / stream
  loading: Ref<boolean>
  refreshing: Ref<boolean>
  pollingNow: Ref<boolean>
  error: Ref<ApiError | Error | null>
  lastStreamEvent: Ref<VirtualizationStreamEventView | null>
  stream: LiveStreamControls<VirtualizationStreamEventView>

  // Actions
  loadAll: (opts?: { silent?: boolean }) => Promise<void>
  loadVms: () => Promise<void>
  loadEvents: () => Promise<void>
  applyUrlQueryState: (next: VirtualizationUrlQueryState) => Promise<void>
  selectPlatform: (platformId: string) => Promise<void>
  selectTreeNode: (nodeId: string) => Promise<void>
  clearTreeSelection: () => Promise<void>
  setRange: (range: UtilizationRange) => Promise<void>
  setTenantFilter: (tenant: string) => Promise<void>
  setIncludeInactiveVms: (include: boolean) => Promise<void>
  setPowerStateFilter: (power: VmPowerState | '') => Promise<void>
  setManagedFilter: (managed: ManagedFilter) => Promise<void>
  setVmSearch: (q: string) => Promise<void>
  setVmSort: (sort: string) => Promise<void>
  setVmPage: (offset: number, limit?: number) => Promise<void>
  setEventSearch: (q: string) => Promise<void>
  setEventLevel: (level: EventLevel | '') => Promise<void>
  setEventPage: (offset: number, limit?: number) => Promise<void>
  toggleIssueRule: (code: string) => void
  togglePlatformHosts: (platformId: string) => Promise<void>
  loadPlatformHostsPage: (platformId: string, offset: number, limit?: number) => Promise<void>
  pollNow: (platformId?: string) => Promise<void>
  exportFilteredVmsCsv: () => Promise<string>
  stop: () => void
}

export function useVirtualizationState(
  options: UseVirtualizationStateOptions = {},
): VirtualizationState {
  const client = options.client ?? apiClient
  const auth = options.auth ?? useAuth()
  const init = options.initialQuery ?? {}

  const platformCapable = ref<boolean>(Boolean(auth.isPlatformAdmin.value))

  const isPlatformAdmin = computed<boolean>(() => {
    if (auth.isPlatformAdmin.value) return true
    if (summary.value) return summary.value.scope === 'platform'
    return platformCapable.value
  })

  const canManage = computed<boolean>(() => auth.hasPermission('virtualization.manage'))
  const canViewSettings = computed<boolean>(() => auth.hasPermission('settings.view'))
  const canManageVirtualizationSettings = computed<boolean>(() =>
    auth.hasPermissions(['settings.view', 'virtualization.manage'], 'all'),
  )

  // URL-backed reactive state
  const selectedPlatformId = ref<string>(init.platform ?? '')
  const selectedNodeId = ref<string>(init.node ?? '')
  const selectedRange = ref<UtilizationRange>(init.range ?? '24h')
  const selectedPowerState = ref<VmPowerState | ''>(init.power ?? '')
  const selectedTenant = ref<string>(normalizeTenantQuery(init.tenant ?? ''))
  const includeInactiveVms = ref<boolean>(Boolean(init.includeInactive))
  const vmSearch = ref<string>(init.q ?? '')
  const selectedManaged = ref<ManagedFilter>(init.managed ?? 'all')

  const urlQueryState = computed<VirtualizationUrlQueryState>(() => ({
    platform: isPlatformAdmin.value ? selectedPlatformId.value : '',
    node: isPlatformAdmin.value ? selectedNodeId.value : '',
    range: isPlatformAdmin.value ? selectedRange.value : '24h',
    power: selectedPowerState.value,
    tenant: isPlatformAdmin.value ? selectedTenant.value : '',
    includeInactive: includeInactiveVms.value,
    q: vmSearch.value,
    managed: isPlatformAdmin.value ? selectedManaged.value : 'all',
  }))

  // Loaded data
  const platforms = ref<PlatformView[]>([])
  const treeNodes = ref<AssetTreeNodeView[]>([])
  const expandedTreeIds = ref<string[]>([])
  const hostVmsByNodeId = ref<Map<string, VmView[]>>(new Map())
  const hostVmsLoadingId = ref<string | null>(null)
  let treeInitialized = false

  const summary = ref<VirtualizationSummaryView | null>(null)
  const utilization = ref<UtilizationView | null>(null)
  const issues = ref<IssuesSummaryView | null>(null)
  const eventsPage = ref<EventListResponse | null>(null)
  const vmsPage = ref<VmListResponse | null>(null)
  const observedTenants = ref<Set<string>>(new Set())

  // Sub-table states
  const vmSort = ref<string>('-running_seconds')
  const vmLimit = ref<number>(25)
  const vmOffset = ref<number>(0)
  const vmsLoading = ref<boolean>(false)
  const exportingCsv = ref<boolean>(false)

  const eventSearch = ref<string>('')
  const eventLevel = ref<EventLevel | ''>('')
  const eventLimit = ref<number>(10)
  const eventOffset = ref<number>(0)
  const eventsLoading = ref<boolean>(false)

  const expandedIssueCodes = ref<string[]>([])
  const expandedHostPlatforms = ref<string[]>([])
  const hostPagesByPlatform = ref<Record<string, PlatformHostPageState>>({})

  // Lifecycle & stream states
  const loading = ref<boolean>(false)
  const refreshing = ref<boolean>(false)
  const pollingNow = ref<boolean>(false)
  const error = ref<ApiError | Error | null>(null)
  const lastStreamEvent = ref<VirtualizationStreamEventView | null>(null)

  let disposed = false
  let inFlightCount = 0
  let queuedRefresh = false
  let requestVersion = 0
  let vmsRequestVersion = 0
  let eventsRequestVersion = 0

  const effectiveScope = computed<VirtualizationScopeFilter>(() => {
    if (!isPlatformAdmin.value) return {}
    return resolveEffectiveScope(selectedPlatformId.value, selectedNodeId.value, treeNodes.value)
  })

  const platformsById = computed(() => {
    const map = new Map<string, { name: string }>()
    for (const p of platforms.value) {
      map.set(p.id, { name: p.name })
    }
    for (const p of summary.value?.by_platform ?? []) {
      if (!map.has(p.platform_id)) {
        map.set(p.platform_id, { name: p.name })
      }
    }
    return map
  })

  const activeScopeLabel = computed<string>(() =>
    describeActiveScope(effectiveScope.value, platformsById.value),
  )

  const kitTreeNodes = computed(() => buildKitTreeNodes(treeNodes.value, hostVmsByNodeId.value))

  const capacityPlatforms = computed<CapacityPlatformItem[]>(() => {
    const s = summary.value
    if (!s || s.scope !== 'platform') return []
    return mergePlatformCapacityItems(s.by_platform, platforms.value)
  })

  const degradedPlatforms = computed<CapacityPlatformItem[]>(() =>
    capacityPlatforms.value.filter(
      (p) =>
        p.status === 'stale' ||
        p.status === 'unreachable' ||
        p.status === 'auth_failed',
    ),
  )

  // UX-006 / §9.9: "Simulated" is per object. A view is simulated only when every platform in
  // scope is; a mix of simulated and real objects gets a legend, never a page-wide label.
  const simulatedScope = computed<'none' | 'all' | 'mixed'>(() => {
    const flags = capacityPlatforms.value.map((p) => p.simulated)
    if (flags.length === 0) {
      const vmFlags = (vmsPage.value?.items ?? []).map((v) => v.simulated)
      if (vmFlags.length > 0) flags.push(...vmFlags)
      else return summary.value?.simulated ? 'all' : 'none'
    }
    if (flags.every(Boolean)) return 'all'
    return flags.some(Boolean) ? 'mixed' : 'none'
  })
  const isSimulatedScope = computed<boolean>(() => simulatedScope.value === 'all')

  const knownTenants = computed<string[]>(() => {
    const set = new Set<string>(observedTenants.value)
    if (selectedTenant.value) set.add(selectedTenant.value)
    for (const p of platforms.value) {
      for (const t of p.shared_with) {
        if (t) set.add(t)
      }
    }
    for (const vm of vmsPage.value?.items ?? []) {
      if (vm.tenant) set.add(vm.tenant)
    }
    return [...set].sort()
  })

  function effectiveVmPowerParam(): VmPowerState | '' {
    if (selectedPowerState.value) return selectedPowerState.value
    return includeInactiveVms.value ? '' : 'powered_on'
  }

  function effectiveVmManagedParam(): boolean | null {
    if (!isPlatformAdmin.value) return null
    if (selectedManaged.value === 'managed') return true
    if (selectedManaged.value === 'unmanaged') return false
    return null
  }

  const eventSourceFactory =
    options.createEventSource ??
    createVirtualizationEventSourceFactory({
      getActiveTenant: () => auth.state.activeTenant,
      onUnauthorized: () => auth.handleSessionExpired(),
    })

  const stream = useLiveStream<VirtualizationStreamEventView>({
    path: VIRTUALIZATION_STREAM_PATH,
    query: () => {
      const q: Record<string, string> = {}
      if (isPlatformAdmin.value) {
        if (effectiveScope.value.platform_id) {
          q.platform_id = effectiveScope.value.platform_id
        }
        if (selectedTenant.value) {
          q.tenant = selectedTenant.value
        }
      }
      return q
    },
    eventTypes: VIRTUALIZATION_STREAM_EVENT_TYPES,
    immediate: false,
    reconnectMs: options.streamReconnectMs ?? 900,
    maxReconnectMs: 5000,
    checkAuthOnError: false,
    createEventSource: eventSourceFactory,
    onEvent: (frame) => {
      if (disposed) return
      lastStreamEvent.value = frame.data
      void loadAll({ silent: true })
    },
  })

  function ensureSelectedTreeAncestorsExpanded(nodes: readonly AssetTreeNodeView[]) {
    const current = new Set(expandedTreeIds.value)
    if (!treeInitialized && nodes.length > 0) {
      treeInitialized = true
      for (const id of defaultExpandedTreeIds(nodes)) {
        current.add(id)
      }
    }
    if (selectedNodeId.value) {
      for (const anc of findTreeAncestorIds(nodes, selectedNodeId.value)) {
        current.add(anc)
      }
    }
    expandedTreeIds.value = [...current]
  }

  async function maybeLoadHostNodeVms(nodeId: string, nodes: readonly AssetTreeNodeView[]) {
    if (!nodeId || !isPlatformAdmin.value) return
    const targetNode = findTreeNodeById(nodes, nodeId)
    if (!targetNode || targetNode.node_type !== 'host' || !targetNode.platform_id || !targetNode.host) {
      return
    }
    hostVmsLoadingId.value = nodeId
    try {
      const res = await fetchVirtualizationVms(
        {
          scope: {
            platform_id: targetNode.platform_id,
            datacenter: targetNode.datacenter ?? undefined,
            cluster: targetNode.cluster ?? undefined,
            host: targetNode.host,
          },
          limit: 25,
          offset: 0,
          sort: 'name',
        },
        client,
      )
      if (disposed) return
      const next = new Map(hostVmsByNodeId.value)
      next.set(nodeId, res.items)
      hostVmsByNodeId.value = next
      if (res.items.length > 0 && !expandedTreeIds.value.includes(nodeId)) {
        expandedTreeIds.value = [...expandedTreeIds.value, nodeId]
      }
    } catch {
      /* non-fatal on-demand tree child load */
    } finally {
      if (hostVmsLoadingId.value === nodeId) {
        hostVmsLoadingId.value = null
      }
    }
  }

  async function loadVms(): Promise<void> {
    if (disposed) return
    const myVer = ++vmsRequestVersion
    vmsLoading.value = true
    try {
      const admin = isPlatformAdmin.value
      const res = await fetchVirtualizationVms(
        {
          scope: admin ? effectiveScope.value : undefined,
          power_state: effectiveVmPowerParam(),
          tenant: admin ? selectedTenant.value || null : null,
          managed: effectiveVmManagedParam(),
          q: vmSearch.value,
          sort: vmSort.value,
          limit: vmLimit.value,
          offset: vmOffset.value,
        },
        client,
      )
      if (disposed || myVer !== vmsRequestVersion) return
      vmsPage.value = res
      for (const item of res.items) {
        if (item.tenant) observedTenants.value.add(item.tenant)
      }
    } catch (err) {
      if (disposed || myVer !== vmsRequestVersion) return
      error.value = err instanceof Error ? err : new Error(String(err))
    } finally {
      if (myVer === vmsRequestVersion) {
        vmsLoading.value = false
      }
    }
  }

  async function loadEvents(): Promise<void> {
    if (disposed || !isPlatformAdmin.value) return
    const myVer = ++eventsRequestVersion
    eventsLoading.value = true
    try {
      const res = await fetchVirtualizationEvents(
        {
          scope: effectiveScope.value,
          level: eventLevel.value,
          q: eventSearch.value,
          limit: eventLimit.value,
          offset: eventOffset.value,
        },
        client,
      )
      if (disposed || myVer !== eventsRequestVersion) return
      eventsPage.value = res
    } catch (err) {
      if (disposed || myVer !== eventsRequestVersion) return
      error.value = err instanceof Error ? err : new Error(String(err))
    } finally {
      if (myVer === eventsRequestVersion) {
        eventsLoading.value = false
      }
    }
  }

  async function loadPlatformHostsPage(
    platformId: string,
    offset: number,
    limit?: number,
  ): Promise<void> {
    if (disposed || !isPlatformAdmin.value) return
    const existing = hostPagesByPlatform.value[platformId]
    const pageLimit = limit ?? existing?.limit ?? 10
    hostPagesByPlatform.value = {
      ...hostPagesByPlatform.value,
      [platformId]: {
        items: existing?.items ?? [],
        total: existing?.total ?? 0,
        limit: pageLimit,
        offset,
        loading: true,
        error: null,
      },
    }
    try {
      const scope = effectiveScope.value
      const scopedToSamePlatform = !scope.platform_id || scope.platform_id === platformId
      const res = await fetchVirtualizationHosts(
        {
          platform_id: platformId,
          datacenter: scopedToSamePlatform ? scope.datacenter : undefined,
          cluster: scopedToSamePlatform ? scope.cluster : undefined,
          q: scopedToSamePlatform && scope.host ? scope.host : undefined,
          limit: pageLimit,
          offset,
          sort: 'name',
        },
        client,
      )
      if (disposed) return
      hostPagesByPlatform.value = {
        ...hostPagesByPlatform.value,
        [platformId]: {
          items: res.items,
          total: res.total,
          limit: res.limit,
          offset: res.offset,
          loading: false,
          error: null,
        },
      }
    } catch (err) {
      if (disposed) return
      hostPagesByPlatform.value = {
        ...hostPagesByPlatform.value,
        [platformId]: {
          items: existing?.items ?? [],
          total: existing?.total ?? 0,
          limit: pageLimit,
          offset,
          loading: false,
          error: err instanceof Error ? err : new Error(String(err)),
        },
      }
    }
  }

  async function loadAll(opts: { silent?: boolean } = {}): Promise<void> {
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
      const assumeAdmin =
        auth.state.initialized ? Boolean(auth.isPlatformAdmin.value) : platformCapable.value

      // 1. Fetch summary first if auth is not yet initialized so we know platform vs tenant scope
      const activeScope = assumeAdmin
        ? resolveEffectiveScope(selectedPlatformId.value, selectedNodeId.value, treeNodes.value)
        : {}

      const summaryPromise = fetchVirtualizationSummary(
        {
          scope: assumeAdmin ? activeScope : undefined,
          tenant: assumeAdmin ? selectedTenant.value || null : null,
        },
        client,
      )

      if (!assumeAdmin) {
        const [sumRes, vmRes] = await Promise.all([
          summaryPromise,
          fetchVirtualizationVms(
            {
              power_state: effectiveVmPowerParam(),
              q: vmSearch.value,
              sort: vmSort.value,
              limit: vmLimit.value,
              offset: vmOffset.value,
            },
            client,
          ),
        ])
        if (disposed || myVersion !== requestVersion) return
        platformCapable.value = sumRes.scope === 'platform'
        summary.value = sumRes
        vmsPage.value = vmRes
        treeNodes.value = []
        platforms.value = []
        utilization.value = null
        issues.value = null
        eventsPage.value = null
        error.value = null

        // If summary revealed caller actually is a platform admin (e.g. uninitialized auth store in unit test), load admin panels
        if (sumRes.scope === 'platform') {
          inFlightCount = Math.max(0, inFlightCount - 1)
          await loadAll({ silent: true })
          return
        }
      } else {
        const [sumRes, treeRes, platRes, utilRes, issuesRes, eventsRes, vmRes] =
          await Promise.all([
            summaryPromise,
            fetchVirtualizationTree(
              {
                platform_id: selectedPlatformId.value || undefined,
              },
              client,
            ),
            fetchVirtualizationPlatforms(client),
            fetchVirtualizationUtilization(
              {
                range: selectedRange.value,
                scope: activeScope,
              },
              client,
            ),
            fetchVirtualizationIssues({ scope: activeScope }, client),
            fetchVirtualizationEvents(
              {
                scope: activeScope,
                level: eventLevel.value,
                q: eventSearch.value,
                limit: eventLimit.value,
                offset: eventOffset.value,
              },
              client,
            ),
            fetchVirtualizationVms(
              {
                scope: activeScope,
                power_state: effectiveVmPowerParam(),
                tenant: selectedTenant.value || null,
                managed: effectiveVmManagedParam(),
                q: vmSearch.value,
                sort: vmSort.value,
                limit: vmLimit.value,
                offset: vmOffset.value,
              },
              client,
            ),
          ])

        if (disposed || myVersion !== requestVersion) return
        platformCapable.value = sumRes.scope === 'platform'
        summary.value = sumRes
        treeNodes.value = treeRes.nodes
        platforms.value = platRes.items
        utilization.value = utilRes
        issues.value = issuesRes
        eventsPage.value = eventsRes
        vmsPage.value = vmRes
        error.value = null

        for (const item of vmRes.items) {
          if (item.tenant) observedTenants.value.add(item.tenant)
        }
        for (const p of platRes.items) {
          for (const t of p.shared_with) {
            if (t) observedTenants.value.add(t)
          }
        }

        ensureSelectedTreeAncestorsExpanded(treeRes.nodes)

        if (selectedNodeId.value.startsWith('host:')) {
          void maybeLoadHostNodeVms(selectedNodeId.value, treeRes.nodes)
        }

        // Refresh any currently expanded host tables so live polls update host utilization too
        if (expandedHostPlatforms.value.length > 0) {
          await Promise.all(
            expandedHostPlatforms.value.map((pid) => {
              const cur = hostPagesByPlatform.value[pid]
              return loadPlatformHostsPage(pid, cur?.offset ?? 0, cur?.limit ?? 10)
            }),
          )
        }
      }

      const latestSeq = summary.value?.last_seq ?? 0
      const currentAfter =
        stream.lastEventId.value !== null && /^\d+$/.test(stream.lastEventId.value)
          ? Number(stream.lastEventId.value)
          : -1
      if (latestSeq > currentAfter) {
        stream.lastEventId.value = String(latestSeq)
      }
      if (stream.state.value === 'idle' || stream.state.value === 'closed') {
        stream.start()
      }
    } catch (err) {
      if (disposed || myVersion !== requestVersion) return
      error.value = err instanceof Error ? err : new Error(String(err))
    } finally {
      inFlightCount = Math.max(0, inFlightCount - 1)
      loading.value = false
      refreshing.value = false
      if (queuedRefresh && !disposed) {
        queuedRefresh = false
        void loadAll({ silent: true })
      }
    }
  }

  async function applyUrlQueryState(next: VirtualizationUrlQueryState): Promise<void> {
    const scopeChanged =
      next.platform !== selectedPlatformId.value ||
      next.node !== selectedNodeId.value ||
      next.range !== selectedRange.value ||
      next.tenant !== selectedTenant.value

    const vmOnlyChanged =
      !scopeChanged &&
      (next.power !== selectedPowerState.value ||
        next.includeInactive !== includeInactiveVms.value ||
        next.q !== vmSearch.value ||
        next.managed !== selectedManaged.value)

    selectedPlatformId.value = next.platform
    selectedNodeId.value = next.node
    selectedRange.value = next.range
    selectedPowerState.value = next.power
    selectedTenant.value = next.tenant
    includeInactiveVms.value = next.includeInactive
    vmSearch.value = next.q
    selectedManaged.value = next.managed

    if (scopeChanged) {
      vmOffset.value = 0
      eventOffset.value = 0
      stream.stop()
      stream.lastEventId.value = null
      await loadAll()
    } else if (vmOnlyChanged) {
      vmOffset.value = 0
      await loadVms()
    }
  }

  async function selectPlatform(platformId: string): Promise<void> {
    if (platformId === selectedPlatformId.value && !selectedNodeId.value) return
    selectedPlatformId.value = platformId
    if (selectedNodeId.value) {
      const nodeScope = parseTreeNodeScope(selectedNodeId.value)
      if (platformId && nodeScope.platform_id && nodeScope.platform_id !== platformId) {
        selectedNodeId.value = ''
      } else if (platformId && !nodeScope.platform_id) {
        selectedNodeId.value = ''
      }
    }
    vmOffset.value = 0
    eventOffset.value = 0
    stream.stop()
    stream.lastEventId.value = null
    await loadAll()
  }

  async function selectTreeNode(nodeId: string): Promise<void> {
    const nextNode = selectedNodeId.value === nodeId ? '' : nodeId
    selectedNodeId.value = nextNode
    vmOffset.value = 0
    eventOffset.value = 0
    await loadAll()
  }

  async function clearTreeSelection(): Promise<void> {
    if (!selectedNodeId.value) return
    selectedNodeId.value = ''
    vmOffset.value = 0
    eventOffset.value = 0
    await loadAll()
  }

  async function setRange(range: UtilizationRange): Promise<void> {
    if (range === selectedRange.value) return
    selectedRange.value = range
    if (!isPlatformAdmin.value) return
    try {
      utilization.value = await fetchVirtualizationUtilization(
        {
          range,
          scope: effectiveScope.value,
        },
        client,
      )
    } catch (err) {
      error.value = err instanceof Error ? err : new Error(String(err))
    }
  }

  async function setTenantFilter(tenant: string): Promise<void> {
    const norm = normalizeTenantQuery(tenant)
    if (norm === selectedTenant.value) return
    selectedTenant.value = norm
    vmOffset.value = 0
    stream.stop()
    stream.lastEventId.value = null
    await loadAll()
  }

  async function setIncludeInactiveVms(include: boolean): Promise<void> {
    if (include === includeInactiveVms.value) return
    includeInactiveVms.value = include
    if (!include && (selectedPowerState.value === 'powered_off' || selectedPowerState.value === 'suspended')) {
      selectedPowerState.value = ''
    }
    vmOffset.value = 0
    await loadVms()
  }

  async function setPowerStateFilter(power: VmPowerState | ''): Promise<void> {
    if (power === selectedPowerState.value) return
    selectedPowerState.value = power
    if (power === 'powered_off' || power === 'suspended' || power === 'unknown') {
      includeInactiveVms.value = true
    }
    vmOffset.value = 0
    await loadVms()
  }

  async function setManagedFilter(managed: ManagedFilter): Promise<void> {
    if (managed === selectedManaged.value) return
    selectedManaged.value = managed
    vmOffset.value = 0
    await loadVms()
  }

  async function setVmSearch(q: string): Promise<void> {
    if (q === vmSearch.value) return
    vmSearch.value = q
    vmOffset.value = 0
    await loadVms()
  }

  async function setVmSort(sort: string): Promise<void> {
    if (sort === vmSort.value) return
    vmSort.value = sort
    vmOffset.value = 0
    await loadVms()
  }

  async function setVmPage(offset: number, limit?: number): Promise<void> {
    vmOffset.value = Math.max(0, offset)
    if (limit !== undefined && limit > 0) {
      vmLimit.value = limit
    }
    await loadVms()
  }

  async function setEventSearch(q: string): Promise<void> {
    if (q === eventSearch.value) return
    eventSearch.value = q
    eventOffset.value = 0
    await loadEvents()
  }

  async function setEventLevel(level: EventLevel | ''): Promise<void> {
    if (level === eventLevel.value) return
    eventLevel.value = level
    eventOffset.value = 0
    await loadEvents()
  }

  async function setEventPage(offset: number, limit?: number): Promise<void> {
    eventOffset.value = Math.max(0, offset)
    if (limit !== undefined && limit > 0) {
      eventLimit.value = limit
    }
    await loadEvents()
  }

  function toggleIssueRule(code: string) {
    const idx = expandedIssueCodes.value.indexOf(code)
    if (idx >= 0) {
      expandedIssueCodes.value = expandedIssueCodes.value.filter((c) => c !== code)
    } else {
      expandedIssueCodes.value = [...expandedIssueCodes.value, code]
    }
  }

  async function togglePlatformHosts(platformId: string): Promise<void> {
    if (expandedHostPlatforms.value.includes(platformId)) {
      expandedHostPlatforms.value = expandedHostPlatforms.value.filter((id) => id !== platformId)
      return
    }
    expandedHostPlatforms.value = [...expandedHostPlatforms.value, platformId]
    await loadPlatformHostsPage(platformId, 0, hostPagesByPlatform.value[platformId]?.limit ?? 10)
  }

  async function pollNow(explicitPlatformId?: string): Promise<void> {
    if (pollingNow.value || !canManage.value) return
    const targetId = explicitPlatformId || effectiveScope.value.platform_id
    const targets = targetId
      ? platforms.value.filter((p) => p.id === targetId && p.enabled)
      : platforms.value.filter((p) => p.enabled && (p.simulated || p.real_vcenter_opted_in))

    const idsToPoll =
      targets.length > 0
        ? targets.map((p) => p.id)
        : targetId
          ? [targetId]
          : (summary.value?.by_platform ?? []).map((p) => p.platform_id)

    if (idsToPoll.length === 0) return

    pollingNow.value = true
    try {
      const results = await Promise.all(
        idsToPoll.map((id) => pollVirtualizationPlatform(id, client)),
      )
      const failed = results.filter((r) => !r.succeeded)
      if (failed.length > 0) {
        pushToast(
          `Poll completed with warnings: ${failed
            .map((f) => `${f.platform.name}: ${f.error_code ?? f.platform.status}`)
            .join('; ')}`,
          { tone: 'warning', code: failed[0]?.error_code ?? undefined },
        )
      } else {
        pushToast(
          `Virtualization poll completed (${results.length} ${results.length === 1 ? 'platform' : 'platforms'} updated).`,
          { tone: 'success' },
        )
      }
      await loadAll({ silent: true })
    } catch (err) {
      pushApiErrorToast(err, 'Virtualization poll failed')
    } finally {
      pollingNow.value = false
    }
  }

  async function exportFilteredVmsCsv(): Promise<string> {
    exportingCsv.value = true
    try {
      const admin = isPlatformAdmin.value
      const rows = await fetchAllFilteredVms(
        {
          scope: admin ? effectiveScope.value : undefined,
          power_state: effectiveVmPowerParam(),
          tenant: admin ? selectedTenant.value || null : null,
          managed: effectiveVmManagedParam(),
          q: vmSearch.value,
          sort: vmSort.value,
        },
        client,
      )
      const csv = buildVmsCsv(rows, { isPlatformAdmin: admin })
      const filename = 'virtualization-vms.csv'
      options.onCsvGenerated?.(filename, csv)
      triggerCsvDownload(filename, csv)
      return csv
    } catch (err) {
      pushApiErrorToast(err, 'CSV export failed')
      throw err
    } finally {
      exportingCsv.value = false
    }
  }

  function stop() {
    disposed = true
    stream.stop()
  }

  watch(
    () => auth.state.activeTenant,
    (nextTenant, prevTenant) => {
      if (disposed || nextTenant === prevTenant || summary.value === null) return
      vmOffset.value = 0
      stream.stop()
      stream.lastEventId.value = null
      void loadAll()
    },
  )

  if (options.autoStart !== false) {
    void loadAll()
  }

  if (getCurrentScope()) {
    onScopeDispose(stop)
  }

  return {
    isPlatformAdmin,
    canManage,
    canViewSettings,
    canManageVirtualizationSettings,
    selectedPlatformId,
    selectedNodeId,
    selectedRange,
    selectedPowerState,
    selectedTenant,
    includeInactiveVms,
    vmSearch,
    selectedManaged,
    urlQueryState,
    treeNodes,
    expandedTreeIds,
    kitTreeNodes,
    hostVmsLoadingId,
    platforms,
    summary,
    capacityPlatforms,
    utilization,
    issues,
    eventsPage,
    vmsPage,
    knownTenants,
    effectiveScope,
    activeScopeLabel,
    isSimulatedScope,
    simulatedScope,
    degradedPlatforms,
    vmSort,
    vmLimit,
    vmOffset,
    vmsLoading,
    exportingCsv,
    eventSearch,
    eventLevel,
    eventLimit,
    eventOffset,
    eventsLoading,
    expandedIssueCodes,
    expandedHostPlatforms,
    hostPagesByPlatform,
    loading,
    refreshing,
    pollingNow,
    error,
    lastStreamEvent,
    stream,
    loadAll,
    loadVms,
    loadEvents,
    applyUrlQueryState,
    selectPlatform,
    selectTreeNode,
    clearTreeSelection,
    setRange,
    setTenantFilter,
    setIncludeInactiveVms,
    setPowerStateFilter,
    setManagedFilter,
    setVmSearch,
    setVmSort,
    setVmPage,
    setEventSearch,
    setEventLevel,
    setEventPage,
    toggleIssueRule,
    togglePlatformHosts,
    loadPlatformHostsPage,
    pollNow,
    exportFilteredVmsCsv,
    stop,
  }
}
