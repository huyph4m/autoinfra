import type { ListResponse } from '../../../shell'

export type KnowledgeKind = 'scenario' | 'blog' | 'presentation' | 'video_demo'
export type EntryAudience = 'private' | 'users' | 'tenant' | 'platform'
export type EntryRight = 'view' | 'use' | 'edit'
export type EntryStatus = 'draft' | 'published' | 'unpublished'
export type DifficultyLevel = 'beginner' | 'intermediate' | 'advanced' | 'expert'
export type AssetKind = 'video' | 'attachment' | 'image' | 'document'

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

export interface BlogBlockView {
  id: string
  kind: 'text' | 'video' | 'document' | 'image'
  markdown?: string | null
  html?: string | null
  video?: VideoView | null
  asset_id?: string | null
  title?: string | null
  alt?: string | null
  caption?: string | null
}

export interface BlogContentView {
  cover_asset_id: string | null
  blocks: BlogBlockView[]
}

export interface VideoChapterView {
  title: string
  timestamp_seconds: number
}

export interface VideoDemoContentView {
  video: VideoView | null
  poster_asset_id: string | null
  description: string
  description_html: string
  chapters: VideoChapterView[]
}

export interface PresentationSlideView {
  number: number
  title: string
  notes: string
}

export interface PresentationOutlineView {
  slide_count: number
  slides: PresentationSlideView[]
  thumbnail_asset_id: string | null
}

export interface PresentationContentView {
  deck_asset_id: string | null
  pdf_asset_id: string | null
  outline: PresentationOutlineView
}

export interface RelatedEntryView {
  id: string
  kind: KnowledgeKind
  status: EntryStatus
  title: string
  summary: string
  category: string
  right: EntryRight
}

export interface DraftView {
  title: string
  summary: string
  category: string
  tags: string[]
  products: string[]
  difficulty: DifficultyLevel | string
  estimated_duration_minutes: number | null
  estimated_resources: ResourcesView
  change_note: string
  author: string
  updated_at: string
  blog?: BlogContentView | null
  video_demo?: VideoDemoContentView | null
  presentation?: PresentationContentView | null
}

export interface EntryCountsView {
  total: number
  by_kind: Record<string, number>
}

export interface EntrySummary {
  id: string
  kind: KnowledgeKind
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
  published_at: string | null
  has_video: boolean
  created_at: string
  updated_at: string
}

export interface EntryListResponse extends ListResponse<EntrySummary> {
  counts_by_kind?: Record<string, number>
}

export interface EntryView extends EntrySummary {
  manage: boolean
  revision: number
  has_unpublished_draft?: boolean
  revision_digest: string | null
  source_scenario_id: string | null
  source_revision_id: string | null
  topology: TopologySummary | null
  video: VideoView | null
  script_version: number | null
  assets: AssetView[]
  related_entries?: RelatedEntryView[]
  blog?: BlogContentView | null
  video_demo?: VideoDemoContentView | null
  presentation?: PresentationContentView | null
  draft?: DraftView | null
}

export interface VersionView {
  number: number
  kind?: KnowledgeKind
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
  blog?: BlogContentView | null
  video_demo?: VideoDemoContentView | null
  presentation?: PresentationContentView | null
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

export interface VideoRefPayload {
  kind: 'link' | 'asset'
  url?: string | null
  asset_id?: string | null
}

export interface BlogBlockPayload {
  id?: string | null
  kind: 'text' | 'video' | 'document' | 'image'
  markdown?: string | null
  video?: VideoRefPayload | null
  asset_id?: string | null
  title?: string | null
  alt?: string | null
  caption?: string | null
}

export interface BlogContentPayload {
  cover_asset_id?: string | null
  blocks: BlogBlockPayload[]
}

export interface VideoChapterPayload {
  title: string
  timestamp_seconds: number
}

export interface VideoDemoContentPayload {
  video?: VideoRefPayload | null
  poster_asset_id?: string | null
  description?: string
  chapters?: VideoChapterPayload[]
}

export interface PresentationSlidePayload {
  number: number
  title?: string
  notes?: string
}

export interface PresentationOutlinePayload {
  slide_count?: number
  slides?: PresentationSlidePayload[]
  thumbnail_asset_id?: string | null
}

export interface PresentationContentPayload {
  deck_asset_id?: string | null
  pdf_asset_id?: string | null
  outline?: PresentationOutlinePayload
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
  kind?: KnowledgeKind
  scenario_id?: string | null
  revision_id?: string | null
  sharing: SharingPayload
  script?: string | null
  blog?: BlogContentPayload | null
  video_demo?: VideoDemoContentPayload | null
  presentation?: PresentationContentPayload | null
  related_entry_ids?: string[]
}

export interface CreateDraftPayload extends EntryMetadataPayload {
  kind: Exclude<KnowledgeKind, 'scenario'>
  sharing?: SharingPayload
  blog?: BlogContentPayload | null
  video_demo?: VideoDemoContentPayload | null
  presentation?: PresentationContentPayload | null
  related_entry_ids?: string[]
}

export interface SaveDraftPayload extends EntryMetadataPayload {
  blog?: BlogContentPayload | null
  video_demo?: VideoDemoContentPayload | null
  presentation?: PresentationContentPayload | null
  related_entry_ids?: string[] | null
  expected_revision?: number | null
}

export interface PublishDraftPayload {
  change_note?: string | null
  expected_version?: number | null
  expected_revision?: number | null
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

export interface ScenarioTopologyNode {
  id: string
  name?: string
  label?: string
  type: string
  role?: string
  zone?: string
  plane?: string
  placement?: {
    physical?: boolean
    vcpu?: number | null
    memory_mb?: number | null
    storage_gb?: number | null
  } | null
}

export interface ScenarioTopologyDocument {
  name?: string
  description?: string
  nodes?: ScenarioTopologyNode[]
  links?: Array<{
    id: string
    type: string
    endpoints?: Array<{ node: string; port?: string }>
  }>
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

export interface ScenarioDetailView extends ApprovedScenarioOption {
  latest_approved_revision_id: string | null
  approved_number: number | null
  topology_hash: string
  topology?: ScenarioTopologyDocument | null
}

export interface ScenarioRevisionOption {
  id: string
  number: number | null
  status: string
  content_hash: string
  comment: string
  submitted_at: string
  topology?: ScenarioTopologyDocument | null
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
