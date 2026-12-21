export { default as VirtualizationView } from './VirtualizationView.vue'
export { default as VirtualizationCapacityWidget } from './components/VirtualizationCapacityWidget.vue'
export { default as ProvisionedVmsWidget } from './components/ProvisionedVmsWidget.vue'
export { default as virtualizationFeature } from './register'

export {
  buildKitTreeNodes,
  buildPlatformCapacityMeters,
  buildVirtualizationQuery,
  buildVmsCsv,
  defaultExpandedTreeIds,
  describeActiveScope,
  findTreeAncestorIds,
  findTreeNodeById,
  formatCount,
  formatDurationSeconds,
  formatHostState,
  formatMemoryMb,
  formatPercent,
  formatPlatformKindLabel,
  formatPowerStateLabel,
  formatRunningTime,
  formatStorageBytes,
  formatUtcTimestamp,
  hostViewToCapacityRow,
  mergePlatformCapacityItems,
  normalizeTenantQuery,
  parseIncludeInactiveQuery,
  parseManagedQuery,
  parseTreeNodeScope,
  parseVirtualizationQuery,
  queriesEqual,
  resolveEffectiveScope,
  toChartSeries,
  triggerCsvDownload,
} from './formatters'

export {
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

export {
  createVirtualizationEventSourceFactory,
  parseSseChunkBuffer,
  type SseFrame,
  type VirtualizationEventSourceOptions,
} from './sseClient'

export {
  useVirtualizationState,
  type PlatformHostPageState,
  type UseVirtualizationStateOptions,
  type VirtualizationState,
} from './useVirtualizationState'

export * from './types'
