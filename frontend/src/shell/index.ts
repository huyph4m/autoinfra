/**
 * Public Shell SDK for Wave 3 feature workspaces (`T54`, `T60`–`T64`, `T67`).
 *
 * Feature tasks import from `../../shell` (or `@/shell`) and register routes + navigation items
 * via `frontend/src/features/<area>/register.ts` using `defineFeature(...)` without editing any shared file.
 */

export {
  API_BASE,
  ApiError,
  CSRF_HEADER,
  IDEMPOTENCY_HEADER,
  TENANT_HEADER,
  type ApiClient,
  type ApiClientContext,
  type ListParams,
  type ListResponse,
  type ProblemDocument,
  type QueryParams,
  type RequestOptions,
  apiClient,
  buildQueryString,
  createApiClient,
  createIdempotencyKey,
} from './api/client'

export {
  type EventSourceFactory,
  type EventSourceLike,
  type LiveStreamControls,
  type LiveStreamEvent,
  type StreamConnectionState,
  type UseLiveStreamOptions,
  type UsePollingOptions,
  useLiveStream,
  usePolling,
} from './api/liveStream'

export {
  type AuthStatus,
  type AuthStore,
  type EffectiveGrantView,
  type EffectivePermissionsResponse,
  type EffectivePermissionView,
  type MeResponse,
  type SignedInResponse,
  type UserView,
  authStore,
  createAuthStore,
  sanitizeRedirectPath,
  useAuth,
} from './auth/store'

export {
  FeatureRegistrationError,
  NAV_GROUP_LABEL_KEYS,
  NAV_GROUP_ORDER,
  type FeatureModule,
  type NavGroup,
  type NavItemSpec,
  type ResolvedNavGroup,
  type RoutePermissionMeta,
  defineFeature,
  discoverFeatures,
  extractNavItems,
  loadFeaturesFromModules,
  visibleNavGroups,
} from './registry'

export {
  SHELL_FEATURES_KEY,
  type CreateShellRouterOptions,
  buildShellRoutes,
  createShellRouter,
} from './router'

export {
  MAX_FREEFORM_STRING_LENGTH,
  MAX_PATTERN_INPUT,
  MAX_QUANTIFIERS,
  MAX_SCHEMA_DEPTH,
  MAX_SCHEMA_PATTERN_LENGTH,
  MAX_SCHEMA_PROPERTIES,
  SUPPORTED_SCHEMA_FORMATS,
  SUPPORTED_SCHEMA_KEYWORDS,
  SUPPORTED_SCHEMA_TYPES,
  UnsupportedSchemaError,
  type JsonSchemaFormat,
  type JsonSchemaSubset,
  type JsonSchemaType,
  type SchemaValidationIssue,
  assertSupportedSchema,
  clonePlain,
  defaultForItem,
  extractSchemaDefaults,
  isSecretRefString,
  looksLikeSecretMaterial,
  patternIsSafe,
  validateAgainstSchema,
} from './schema/jsonSchema'

export {
  type LocaleCode,
  type MessageDictionary,
  currentLocale,
  registerMessages,
  setLocale,
  t,
  useI18n,
} from './i18n/strings'

export {
  type ConfirmOptions,
  type ConfirmResult,
  requestConfirmation,
  settleConfirmation,
  useConfirm,
} from './composables/confirm'

export {
  type PushToastOptions,
  type ToastItem,
  type ToastTone,
  clearToasts,
  dismissToast,
  pushApiErrorToast,
  pushToast,
  useToasts,
} from './composables/toasts'

export {
  type ShellDensity,
  type ShellTheme,
  type ThemePreference,
  applyDensity,
  applyTheme,
  resolveTheme,
  toggleTheme,
  useTheme,
} from './composables/theme'

export {
  type DataTableColumn,
  type TableQueryState,
  applyClientTableOps,
  ariaSortFor,
  nextSortToken,
  parseSortToken,
} from './components/dataTableUtils'

export {
  type BadgeEmphasis,
  type BadgeTone,
  type StatusMeta,
  formatBadgeLabel,
  formatStatusSentence,
  resolveBadgeTone,
  resolveStatusMeta,
} from './components/statusMeta'

export { default as ConfirmDialog } from './components/ConfirmDialog.vue'
export { default as ConfirmHost } from './components/ConfirmHost.vue'
export { default as DataTable } from './components/DataTable.vue'
export { default as EmptyState } from './components/EmptyState.vue'
export { default as ErrorBanner } from './components/ErrorBanner.vue'
export { default as LoadingState } from './components/LoadingState.vue'
export { default as ModalDialog } from './components/ModalDialog.vue'
export { default as SchemaForm } from './components/SchemaForm.vue'
export { default as Icon } from './components/Icon.vue'
export { default as Panel } from './components/Panel.vue'
export { default as LiveIndicator } from './components/LiveIndicator.vue'
export { formatAge, formatClock, formatCountdown, truncateMiddle } from './composables/time'
export { default as OverflowMenu, type OverflowAction } from './components/OverflowMenu.vue'
export { default as Popover } from './components/Popover.vue'
export { default as CommandPalette } from './components/CommandPalette.vue'
export { type OverlayOptions, canTeleport, focusableWithin, overlayDepth, useOverlay } from './composables/overlay'
export {
  type TrackedJob,
  type JobStatus,
  extractJob,
  installJobTracking,
  trackJob,
  useJobs,
} from './composables/jobs'
export { type ApprovalItem, refreshApprovals, useApprovals } from './composables/approvals'
export {
  type RailGroup,
  type RailGroupId,
  type RailItem,
  RAIL_GROUP_LABELS,
  RAIL_GROUP_ORDER,
  buildRail,
  findActiveRailItem,
} from './navigation/rail'
export {
  type Crumb,
  type PageObjectContext,
  buildCrumbs,
  buildDocumentTitle,
  clearPageObject,
  readPageObject,
  usePageObject,
} from './navigation/breadcrumbs'
export { ICON_PATHS, hasIcon, resolveIconPath } from './icons/iconPaths'
export { default as ShellIcon } from './components/ShellIcon.vue'
export { default as ShellLayout } from './components/ShellLayout.vue'
export { default as SlideDrawer } from './components/SlideDrawer.vue'
export { default as StatusBadge } from './components/StatusBadge.vue'
export { default as ToastHost } from './components/ToastHost.vue'

export {
  type ChartPoint,
  type ChartSeries,
  type ChartScale,
  type DropzoneRejection,
  type DropzoneResult,
  type FileLike,
  type FlatTreeRow,
  type MeterLevel,
  type MeterModel,
  type NavKey,
  type SettingsLink,
  type SplitAction,
  type TabItem,
  type TreeKeyResult,
  type TreeNodeData,
  type WizardState,
  type WizardStepDef,
  type WizardStepState,
  SERIES_COLORS,
  addTag,
  buildScale,
  filterSuggestions,
  flattenTree,
  formatAxisTick,
  formatBytes,
  formatTime,
  formatValue,
  hasEnteredData,
  latestPoint,
  linePath,
  meterModel,
  moveIndex,
  navKeyFor,
  niceCeil,
  normaliseTag,
  removeTag,
  screenFiles,
  treeKey,
  wizardBack,
  wizardNext,
  wizardStepStates,
} from './components/kit/kitLogic'

export { default as FileDropzone } from './components/kit/FileDropzone.vue'
export { default as FormField } from './components/kit/FormField.vue'
export { default as LineChart } from './components/kit/LineChart.vue'
export { default as MeterBar } from './components/kit/MeterBar.vue'
export { default as SettingsDirectory } from './components/kit/SettingsDirectory.vue'
export { default as Sparkline } from './components/kit/Sparkline.vue'
export { default as SplitButton } from './components/kit/SplitButton.vue'
export { default as TagInput } from './components/kit/TagInput.vue'
export { default as Tabs } from './components/kit/Tabs.vue'
export { default as TreeView } from './components/kit/TreeView.vue'
export { default as WizardStepper } from './components/kit/WizardStepper.vue'
