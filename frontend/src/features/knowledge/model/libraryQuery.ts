import type { LocationQuery, LocationQueryRaw } from 'vue-router'
import type { DifficultyLevel, EntryStatus } from './types'

export type LibraryKindTab = 'all' | string
export type LibraryViewMode = 'cards' | 'table'

export interface LibraryQueryState {
  kind: LibraryKindTab
  q: string
  category: string
  product: string
  tag: string
  difficulty: '' | DifficultyLevel
  status: EntryStatus
  sort: string
  view: LibraryViewMode
}

export const DEFAULT_LIBRARY_QUERY: Readonly<LibraryQueryState> = {
  kind: 'all',
  q: '',
  category: '',
  product: '',
  tag: '',
  difficulty: '',
  status: 'published',
  sort: 'title',
  view: 'cards',
}

const VALID_DIFFICULTIES = new Set<DifficultyLevel>([
  'beginner',
  'intermediate',
  'advanced',
  'expert',
])

const VALID_STATUSES = new Set<EntryStatus>(['draft', 'published', 'unpublished'])

const VALID_SORTS = new Set<string>([
  'title',
  '-title',
  'kind',
  '-kind',
  'category',
  '-category',
  'difficulty',
  '-difficulty',
  'published_at',
  '-published_at',
  'updated_at',
  '-updated_at',
  'version',
  '-version',
])

function firstString(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

export function parseLibraryQuery(
  query: LocationQuery | Record<string, unknown>,
  opts: { allowNonPublished?: boolean } = {},
): LibraryQueryState {
  const rawKind = firstString(query.kind).trim()
  const kind: LibraryKindTab =
    rawKind && /^[a-z0-9][a-z0-9_-]{0,39}$/.test(rawKind) ? rawKind : 'all'

  const q = firstString(query.q).slice(0, 200)
  const category = firstString(query.category).trim().slice(0, 40)
  const product = firstString(query.product).trim().slice(0, 40)
  const tag = firstString(query.tag).trim().slice(0, 40)

  const rawDiff = firstString(query.difficulty).trim() as DifficultyLevel
  const difficulty: '' | DifficultyLevel = VALID_DIFFICULTIES.has(rawDiff) ? rawDiff : ''

  const rawStatus = firstString(query.status).trim() as EntryStatus
  const allowNonPub = opts.allowNonPublished ?? true
  const status: EntryStatus =
    VALID_STATUSES.has(rawStatus) && (allowNonPub || rawStatus === 'published')
      ? rawStatus
      : 'published'

  const rawSort = firstString(query.sort).trim()
  const sort = VALID_SORTS.has(rawSort) ? rawSort : 'title'

  const rawView = firstString(query.view).trim()
  const view: LibraryViewMode = rawView === 'table' ? 'table' : 'cards'

  return {
    kind,
    q,
    category,
    product,
    tag,
    difficulty,
    status,
    sort,
    view,
  }
}

export function serializeLibraryQuery(state: LibraryQueryState): LocationQueryRaw {
  const out: LocationQueryRaw = {}
  if (state.kind && state.kind !== 'all') out.kind = state.kind
  if (state.q.trim()) out.q = state.q.trim()
  if (state.category) out.category = state.category
  if (state.product) out.product = state.product
  if (state.tag) out.tag = state.tag
  if (state.difficulty) out.difficulty = state.difficulty
  if (state.status !== 'published') out.status = state.status
  if (state.sort && state.sort !== 'title') out.sort = state.sort
  if (state.view === 'table') out.view = 'table'
  return out
}

export function libraryQueriesEqual(a: LibraryQueryState, b: LibraryQueryState): boolean {
  return (
    a.kind === b.kind &&
    a.q.trim() === b.q.trim() &&
    a.category === b.category &&
    a.product === b.product &&
    a.tag === b.tag &&
    a.difficulty === b.difficulty &&
    a.status === b.status &&
    a.sort === b.sort &&
    a.view === b.view
  )
}
