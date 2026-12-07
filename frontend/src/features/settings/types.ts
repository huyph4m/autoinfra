import type { ListResponse } from '../../shell'

export type SettingApply = 'live' | 'restart' | 'deployment'
export type SettingSource = 'default' | 'environment' | 'settings'
export type SettingValueType =
  | 'boolean'
  | 'integer'
  | 'number'
  | 'choice'
  | 'string'
  | 'path'
  | 'secret_ref'
  | 'cidr'
  | 'endpoint'
  | 'list'
  | 'object'
  | 'tenant_quotas'
  | 'status'

export interface SettingPropertyConstraint {
  type?: string
  minimum?: number
  exclusive_minimum?: number
  maximum?: number
  unit?: string
}

export interface SettingBoundsView {
  minimum: number | null
  exclusive_minimum: number | null
  maximum: number | null
  choices: string[]
  unit: string | null
  pattern: string | null
  properties: Record<string, SettingPropertyConstraint> | null
  summary: string
}

export interface SettingItemView {
  key: string
  settings_field: string | null
  sub_fields: string[]
  section: string
  page: string
  page_id: string
  label: string
  description: string
  value_type: SettingValueType
  bounds: SettingBoundsView
  default: unknown
  source_variables: string[]
  apply: SettingApply
  editable: boolean
  sensitive: boolean
  warning: string | null
  read_only_reason: string | null
  effective_value: unknown
  stored_value: unknown
  has_stored_value: boolean
  pending_value: unknown
  pending_restart: boolean
  source: SettingSource
  revision: number
  change_id: string | null
  updated_at: string | null
  updated_by: string | null
  secret_resolved: boolean | null
  can_edit: boolean
}

export interface SettingsPageGroupView {
  section: string
  page: string
  page_id: string
  items: SettingItemView[]
}

export interface SettingsCatalogList extends ListResponse<SettingItemView> {
  pages: SettingsPageGroupView[]
  pending_restart_count: number
}

export interface PendingRestartView {
  key: string
  label: string
  page: string
  page_id: string
  apply: SettingApply
  effective_value: unknown
  pending_value: unknown
  revision: number
  change_id: string | null
  updated_at: string | null
  updated_by: string | null
}

export interface OverriddenEnvVarView {
  key: string
  variable: string
  environment_value: unknown
  effective_value: unknown
}

export interface BootstrapAssignmentView {
  user: string
  role: string
  tenant: string
}

export interface BootstrapStatusView {
  configured: boolean
  login: string | null
  display_name: string | null
  tenant: string | null
  password_ref: string | null
  password_variable: string | null
  password_ref_resolved: boolean | null
  platform_admin_exists: boolean
  assignments: BootstrapAssignmentView[]
}

export interface SecretUsageView {
  kind: string
  id: string
  name: string
  tenant: string | null
}

export interface SecretVersionStatusView {
  version: number
  username_variable: string
  password_variable: string
  file_dir_variable: string
  resolved: boolean
  resolved_from: string | null
}

export interface SecretReferenceStatusView {
  ref: string
  used_by: SecretUsageView[]
  versions: SecretVersionStatusView[]
  resolved: boolean
}

export interface SetupChecklistStatusView {
  platform_admin_exists: boolean
  durable_storage: boolean
  tenant_quota_configured: boolean
  virtualization_platform_polled?: boolean
  health_scheduler_enabled: boolean
  instance_sweeper_enabled: boolean
  all_secrets_resolved: boolean
}

export interface SettingsStatusView {
  storage: string
  storage_persistent: boolean
  storage_warning: string | null
  pending_restarts: PendingRestartView[]
  overridden_env_vars: OverriddenEnvVarView[]
  redundant_stored_settings: string[]
  bootstrap: BootstrapStatusView
  secret_references: SecretReferenceStatusView[]
  setup_checklist: SetupChecklistStatusView
  encrypted_secret_store_available: boolean
}

export const QUOTA_DIMENSION_KEYS = [
  'vcpu',
  'memory_mb',
  'storage_gb',
  'physical_duts',
  'generator_ports',
  'licenses',
  'access_grants',
] as const

export type QuotaDimensionKey = (typeof QUOTA_DIMENSION_KEYS)[number]

export type QuotaDimensionsRecord = Record<QuotaDimensionKey, number>

export interface ParsedInventorySiteSummary {
  site: string
  provider: string
  capacity_vcpu: number
  capacity_memory_mb: number
  capacity_storage_gb: number
}
