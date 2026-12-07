import type { Component } from 'vue'
import type {
  BlogContentPayload,
  EntryRight,
  EntrySummary,
  EntryView,
  KnowledgeKind,
  PresentationContentPayload,
  VersionView,
  VideoDemoContentPayload,
} from '../model/types'
import FallbackKindCard from './FallbackKindCard.vue'
import FallbackKindWorkspace from './FallbackKindWorkspace.vue'

export interface KnowledgeKindCardProps {
  entry: EntrySummary
}

export interface KnowledgeKindReaderProps {
  entry: EntryView
  selectedVersion: VersionView | null
  versions: readonly VersionView[]
  canEdit: boolean
  canManage: boolean
  canUse: boolean
  canLaunch: boolean
}

export type KindDraftContentPayload =
  | BlogContentPayload
  | VideoDemoContentPayload
  | PresentationContentPayload
  | Record<string, unknown>
  | null

export interface KnowledgeKindEditorProps extends KnowledgeKindReaderProps {
  /** Working kind-specific draft payload staged in the Entry Workspace (`blog`, `video_demo`, `presentation`). */
  draftContent: KindDraftContentPayload
}

export interface KnowledgeKindModule {
  /** API kind identifier (`'scenario'`, `'blog'`, `'presentation'`, `'video_demo'`, or custom kind slug). */
  kind: KnowledgeKind | string
  /** Singular display label (`'Scenario'`, `'Blog'`, `'Presentation'`, `'Video demo'`). */
  label: string
  /** Plural tab display label (`'Scenarios'`, `'Blogs'`, `'Presentations'`, `'Video demos'`). */
  pluralLabel: string
  /** Upper-case badge text (`'SCENARIO'`, `'BLOG'`, `'PRESENTATION'`, `'VIDEO DEMO'`). */
  badgeLabel: string
  /** `ShellIcon` icon name (`'scenarios'`, `'blog'`, `'presentation'`, `'video'`). */
  icon: string
  /** Deterministic tab and `+ New` menu sort order (lower renders first). */
  order: number
  /** Permissions required to create a new entry of this kind (defaults to `['knowledge.publish']`). */
  createPermissions: readonly string[]
  /** Creation workflow from `+ New`: `'modal'` opens `createModal`; `'draft'` creates a draft and opens `/knowledge/:id/edit`. */
  createMode: 'modal' | 'draft'
  /** Whether the kind supports `PUT /entries/:id/draft` and `POST /entries/:id/publish` (`false` for `scenario`). */
  supportsDraft: boolean
  /** Rights offered in Sharing for this kind (Amendment A4.6). */
  supportedRights: readonly EntryRight[]
  /** Library card component (`{ entry: EntrySummary }`). */
  card: Component
  /** Entry workspace reader component (`/knowledge/:id` and Preview mode). */
  reader: Component
  /** Entry workspace editor component (`/knowledge/:id/edit`). */
  editor: Component
  /** Optional creation wizard modal when `createMode === 'modal'`. */
  createModal?: Component
  /** True only for built-in placeholder descriptors before a kind folder registers itself. */
  isFallback?: boolean
}

export type KnowledgeKindSpec = Omit<
  KnowledgeKindModule,
  | 'badgeLabel'
  | 'order'
  | 'createPermissions'
  | 'createMode'
  | 'supportsDraft'
  | 'supportedRights'
> & {
  badgeLabel?: string
  order?: number
  createPermissions?: readonly string[]
  createMode?: 'modal' | 'draft'
  supportsDraft?: boolean
  supportedRights?: readonly EntryRight[]
}

export class KindRegistrationError extends Error {
  override readonly name = 'KindRegistrationError'
}

const KIND_ID_RE = /^[a-z0-9][a-z0-9_-]{0,39}$/

/**
 * Type-checking and default-filling helper for `frontend/src/features/knowledge/kinds/<slug>/register.ts`.
 * T84 (`kinds/blog/register.ts`, `kinds/video-demo/register.ts`) and T85 (`kinds/presentation/register.ts`)
 * export `default defineKnowledgeKind({ ... })` with zero edits to any shared file.
 */
export function defineKnowledgeKind(spec: KnowledgeKindSpec): KnowledgeKindModule {
  const isScenario = spec.kind === 'scenario'
  return {
    ...spec,
    badgeLabel: spec.badgeLabel ?? spec.label.toUpperCase(),
    order: spec.order ?? 100,
    createPermissions: spec.createPermissions ?? ['knowledge.publish'],
    createMode: spec.createMode ?? (isScenario ? 'modal' : 'draft'),
    supportsDraft: spec.supportsDraft ?? !isScenario,
    supportedRights: spec.supportedRights ?? (isScenario ? ['view', 'use', 'edit'] : ['view', 'edit']),
  }
}

function extractKindExport(sourcePath: string, rawModule: unknown): KnowledgeKindModule {
  if (!rawModule || typeof rawModule !== 'object') {
    throw new KindRegistrationError(
      `Knowledge kind module "${sourcePath}" must export a KnowledgeKindModule (default or named 'kindModule').`,
    )
  }
  const mod = rawModule as { default?: unknown; kindModule?: unknown }
  const candidate = (mod.default ?? mod.kindModule) as KnowledgeKindSpec | undefined
  if (!candidate || typeof candidate !== 'object') {
    throw new KindRegistrationError(
      `Knowledge kind module "${sourcePath}" has no default or 'kindModule' export.`,
    )
  }
  if (!candidate.kind || typeof candidate.kind !== 'string' || !KIND_ID_RE.test(candidate.kind)) {
    throw new KindRegistrationError(
      `Knowledge kind module "${sourcePath}" has an invalid kind id "${String(candidate.kind)}".`,
    )
  }
  if (!candidate.label || typeof candidate.label !== 'string') {
    throw new KindRegistrationError(
      `Knowledge kind module "${sourcePath}" (${candidate.kind}) must declare a non-empty label.`,
    )
  }
  if (!candidate.pluralLabel || typeof candidate.pluralLabel !== 'string') {
    throw new KindRegistrationError(
      `Knowledge kind module "${sourcePath}" (${candidate.kind}) must declare a non-empty pluralLabel.`,
    )
  }
  if (!candidate.card || !candidate.reader || !candidate.editor) {
    throw new KindRegistrationError(
      `Knowledge kind module "${sourcePath}" (${candidate.kind}) must export card, reader, and editor components.`,
    )
  }
  return defineKnowledgeKind(candidate)
}

/**
 * Pure loader over a Vite `import.meta.glob` map (or unit-test fixture map, T83 c2).
 * Deterministic ordering by `(order, kind)`; fails closed on malformed or duplicate kind IDs.
 */
export function loadKindsFromModules(globMap: Record<string, unknown>): KnowledgeKindModule[] {
  const seen = new Set<string>()
  const modules: KnowledgeKindModule[] = []

  for (const path of Object.keys(globMap).sort()) {
    const parsed = extractKindExport(path, globMap[path])
    if (seen.has(parsed.kind)) {
      throw new KindRegistrationError(
        `Duplicate knowledge kind "${parsed.kind}" in "${path}".`,
      )
    }
    seen.add(parsed.kind)
    modules.push(parsed)
  }

  return modules.sort((a, b) => {
    if (a.order !== b.order) return a.order - b.order
    return a.kind.localeCompare(b.kind)
  })
}

/**
 * Built-in API kind fallbacks so `blog`, `presentation`, and `video_demo` work cleanly in the
 * Library tabs, `+ New` menu, and Entry Workspace before T84 and T85 drop their folders in.
 * As soon as a folder `kinds/<slug>/register.ts` exports that `kind`, it replaces the fallback
 * automatically without editing this or any other shared file.
 */
export const PLATFORM_KIND_FALLBACKS: readonly KnowledgeKindModule[] = [
  {
    ...defineKnowledgeKind({
      kind: 'scenario',
      label: 'Scenario',
      pluralLabel: 'Scenarios',
      badgeLabel: 'SCENARIO',
      icon: 'scenarios',
      order: 10,
      createMode: 'modal',
      supportsDraft: false,
      supportedRights: ['view', 'use', 'edit'],
      card: FallbackKindCard,
      reader: FallbackKindWorkspace,
      editor: FallbackKindWorkspace,
    }),
    isFallback: true,
  },
  {
    ...defineKnowledgeKind({
      kind: 'blog',
      label: 'Blog',
      pluralLabel: 'Blogs',
      badgeLabel: 'BLOG',
      icon: 'blog',
      order: 20,
      createMode: 'draft',
      supportsDraft: true,
      supportedRights: ['view', 'edit'],
      card: FallbackKindCard,
      reader: FallbackKindWorkspace,
      editor: FallbackKindWorkspace,
    }),
    isFallback: true,
  },
  {
    ...defineKnowledgeKind({
      kind: 'presentation',
      label: 'Presentation',
      pluralLabel: 'Presentations',
      badgeLabel: 'PRESENTATION',
      icon: 'presentation',
      order: 30,
      createMode: 'draft',
      supportsDraft: true,
      supportedRights: ['view', 'edit'],
      card: FallbackKindCard,
      reader: FallbackKindWorkspace,
      editor: FallbackKindWorkspace,
    }),
    isFallback: true,
  },
  {
    ...defineKnowledgeKind({
      kind: 'video_demo',
      label: 'Video demo',
      pluralLabel: 'Video demos',
      badgeLabel: 'VIDEO DEMO',
      icon: 'video',
      order: 40,
      createMode: 'draft',
      supportsDraft: true,
      supportedRights: ['view', 'edit'],
      card: FallbackKindCard,
      reader: FallbackKindWorkspace,
      editor: FallbackKindWorkspace,
    }),
    isFallback: true,
  },
]

/**
 * Merge discovered kind folders over platform API kind fallbacks, preserving any extra
 * custom/test kinds discovered from folders.
 */
export function resolveKnowledgeKinds(
  discovered: readonly KnowledgeKindModule[],
  fallbacks: readonly KnowledgeKindModule[] = PLATFORM_KIND_FALLBACKS,
): KnowledgeKindModule[] {
  const byKind = new Map<string, KnowledgeKindModule>()
  for (const fb of fallbacks) {
    byKind.set(fb.kind, fb)
  }
  for (const mod of discovered) {
    byKind.set(mod.kind, mod)
  }
  return Array.from(byKind.values()).sort((a, b) => {
    if (a.order !== b.order) return a.order - b.order
    return a.kind.localeCompare(b.kind)
  })
}

let cachedKinds: KnowledgeKindModule[] | null = null

/**
 * Auto-discover all kind modules at `frontend/src/features/knowledge/kinds/<slug>/register.ts`
 * (or `index.ts`) via Vite `import.meta.glob`, merged with platform API kind fallbacks.
 */
export function discoverKnowledgeKinds(): KnowledgeKindModule[] {
  if (cachedKinds) return cachedKinds
  const registerMods = import.meta.glob('./*/register.ts', { eager: true })
  const indexMods = import.meta.glob('./*/index.ts', { eager: true })
  // If a folder provides both `register.ts` and `index.ts` (re-exporting `register.ts`), prefer `register.ts`.
  const mergedMap: Record<string, unknown> = { ...registerMods }
  for (const [path, mod] of Object.entries(indexMods)) {
    const folder = path.split('/')[1]
    if (!folder || `./${folder}/register.ts` in mergedMap) continue
    mergedMap[path] = mod
  }
  const discovered = loadKindsFromModules(mergedMap)
  cachedKinds = resolveKnowledgeKinds(discovered)
  return cachedKinds
}

export function getKnowledgeKindModule(
  kind: string,
  kinds: readonly KnowledgeKindModule[] = discoverKnowledgeKinds(),
): KnowledgeKindModule {
  const found = kinds.find((k) => k.kind === kind)
  if (found) return found
  return {
    ...defineKnowledgeKind({
      kind,
      label: kind.replace(/_/g, ' '),
      pluralLabel: `${kind.replace(/_/g, ' ')}s`,
      icon: 'knowledge',
      order: 999,
      card: FallbackKindCard,
      reader: FallbackKindWorkspace,
      editor: FallbackKindWorkspace,
    }),
    isFallback: true,
  }
}
