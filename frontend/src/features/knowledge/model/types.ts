export type EntryAudience = 'private' | 'users' | 'tenant' | 'platform'
export type EntryRight = 'view' | 'use' | 'edit'
export type EntryStatus = 'published' | 'unpublished'
export type DifficultyLevel = 'beginner' | 'intermediate' | 'advanced' | 'expert'
export type AssetKind = 'video' | 'attachment'

export interface SharingView {
  audience: EntryAudience
  right: EntryRight
  users: string[]
}

export interface ResourcesView {
  vcpu: number
  memory_mb: number
  storage_gb: number
}

export interface VideoView {
  kind: 'link' | 'asset'
  url: string | null
  asset_id: string | null
}

export interface AssetView {
  id: string
  kind: AssetKind
  name: string
  media_type: string
  size: number
  digest: string
  created_by: string
  created_at: string
  download: string
}

export interface TopologySummary {
  node_count: number
  link_count: number
  node_types: string[]
}

export interface EntrySummary {
  id: string
  tenant: string
  owner: string
  status: EntryStatus
  sharing: SharingView
  right: EntryRight
  version: number
  title: string
  summary: string
  category: string
  tags: string[]
  products: string[]
  difficulty: DifficultyLevel | string
  estimated_duration_minutes: number | null
  estimated_resources: ResourcesView
  author: string
  change_note: string
  published_at: string
  has_video: boolean
  created_at: string
  updated_at: string
}

export interface EntryView extends EntrySummary {
  manage: boolean
  revision_digest: string
  source_scenario_id: string | null
  source_revision_id: string | null
  topology: TopologySummary
  video: VideoView | null
  script_version: number | null
  assets: AssetView[]
}

export interface VersionView {
  number: number
  title: string
  summary: string
  category: string
  tags: string[]
  products: string[]
  difficulty: DifficultyLevel | string
  change_note: string
  author: string
  published_at: string
  revision_digest: string
}

export interface VersionListResponse {
  items: VersionView[]
}

export interface ScriptView {
  number: number
  markdown: string
  html: string
  author: string
  created_at: string
  change_note: string
  digest: string
}

export interface ScriptRevisionView {
  number: number
  author: string
  created_at: string
  change_note: string
  digest: string
  bytes: number
}

export interface ScriptHistoryResponse {
  items: ScriptRevisionView[]
}

export interface AssetsResponse {
  items: AssetView[]
}

export interface UploadView {
  id: string
  entry_id: string
  kind: AssetKind
  name: string
  declared_type: string
  declared_size: number
  received: number
  complete: boolean
}

export interface UsedView {
  scenario_id: string
  title: string
  origin: {
    kind: string
    id: string | null
    topology_hash: string | null
  }
}

export interface SharingPayload {
  audience: EntryAudience
  right: EntryRight
  users: string[]
}

export interface EntryMetadataPayload {
  title: string
  summary: string
  category: string
  tags: string[]
  products: string[]
  difficulty: DifficultyLevel
  estimated_duration_minutes: number | null
  estimated_resources: ResourcesView
  change_note: string
}

export interface PublishEntryPayload extends EntryMetadataPayload {
  scenario_id: string
  revision_id?: string | null
  sharing: SharingPayload
  script?: string | null
}

export interface NewVersionPayload extends EntryMetadataPayload {
  revision_id?: string | null
  use_latest?: boolean
  expected_version?: number | null
}

export interface SaveScriptPayload {
  markdown: string
  change_note?: string
  expected_version?: number | null
}

export interface UseEntryPayload {
  title?: string | null
  project?: string | null
}

export interface LaunchEntryPayload {
  scenario_id?: string | null
  window: {
    start: string
    end: string
  }
  variables?: Record<string, unknown>
  connection?: string | null
  project?: string | null
  title?: string | null
}

export interface LaunchedInstanceSummary {
  id: string
  title: string
  scenario_id: string
  revision_id: string
  state: string
  window_start: string | null
  window_end: string | null
}

export interface LaunchEntryResponse {
  instance: LaunchedInstanceSummary
  job: {
    id: string
    kind: string
    status: string
  }
  replayed: boolean
}

export interface ApprovedScenarioOption {
  id: string
  title: string
  summary: string
  tags: string[]
  status: string
  owner: string
  version: number
}

export interface ScenarioRevisionOption {
  id: string
  number: number | null
  status: string
  content_hash: string
  comment: string
  submitted_at: string
  topology?: {
    name?: string
    nodes?: Array<{
      id: string
      name: string
      type: string
      role?: string
      zone?: string
    }>
    links?: Array<{
      id: string
      type: string
      endpoints?: Array<{ node: string; port?: string }>
    }>
  } | null
}

export interface ConnectionOption {
  id: string
  name: string
  connection_type: string
}

export interface DirectoryUserOption {
  id: string
  login: string
  display_name: string
}
