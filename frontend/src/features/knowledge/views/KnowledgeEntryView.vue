<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import {
  RouterLink,
  onBeforeRouteLeave,
  onBeforeRouteUpdate,
  useRoute,
  useRouter,
} from 'vue-router'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  FormField,
  LoadingState,
  ShellIcon,
  StatusBadge,
  TagInput,
  useAuth,
  useConfirm,
  useToasts,
} from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import CategoryPicker from '../components/CategoryPicker.vue'
import LaunchEntryModal from '../components/LaunchEntryModal.vue'
import NewVersionModal from '../components/NewVersionModal.vue'
import ShareEntryModal from '../components/ShareEntryModal.vue'
import {
  type KindDraftContentPayload,
  type KnowledgeKindModule,
  discoverKnowledgeKinds,
  getKnowledgeKindModule,
} from '../kinds/registry'
import { type FieldErrorMap, extractFieldErrorsFromApiError } from '../model/fieldErrors'
import { renderSafeMarkdown } from '../model/markdownSafe'
import type {
  BlogContentPayload,
  BlogContentView,
  DifficultyLevel,
  DirectoryUserOption,
  EntryAudience,
  EntryRight,
  EntryView,
  LaunchEntryResponse,
  PresentationContentPayload,
  VersionView,
  VideoDemoContentPayload,
  VideoDemoContentView,
} from '../model/types'
import {
  TAG_PATTERN,
  normalizeSharingPayload,
  validateTagList,
} from '../model/uploadValidation'
import '../styles/knowledge.css'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()
const latestCheckboxId = useId()

const registeredKinds = computed<KnowledgeKindModule[]>(() => discoverKnowledgeKinds())

const entry = ref<EntryView | null>(null)
const versions = ref<VersionView[]>([])
const selectedVersionNumber = ref<number>(1)
const selectedVersionData = ref<VersionView | null>(null)
const directoryUsers = ref<DirectoryUserOption[]>([])

const loading = ref(true)
const notFound = ref(false)
const pageError = ref<ApiError | { code?: string; message?: string } | null>(null)
const actionError = ref<ApiError | { code?: string; message?: string } | null>(null)
const detailsErrors = ref<FieldErrorMap>({})
const sharingErrors = ref<FieldErrorMap>({})

const usingScenario = ref(false)
const statusMutating = ref(false)
const savingDraft = ref(false)
const publishing = ref(false)
const savingSharing = ref(false)
const isPreviewing = ref(false)
const bypassLeaveGuard = ref(false)

const shareModalOpen = ref(false)
const launchModalOpen = ref(false)
const newVersionModalOpen = ref(false)
const launchedResult = ref<LaunchEntryResponse | null>(null)

// Editable Details form state (for `/knowledge/:id/edit`)
interface DetailsSnapshot {
  title: string
  summary: string
  category: string
  difficulty: DifficultyLevel
  tags: string[]
  products: string[]
  changeNote: string
  durationMinutes: string
  vcpu: string
  memoryMb: string
  storageGb: string
  useLatestRevision: boolean
}

const editTitle = ref('')
const editSummary = ref('')
const editCategory = ref('general')
const editDifficulty = ref<DifficultyLevel>('intermediate')
const editTags = ref<string[]>([])
const editProducts = ref<string[]>([])
const editChangeNote = ref('')
const editDurationMinutes = ref('')
const editVcpu = ref('0')
const editMemoryMb = ref('0')
const editStorageGb = ref('0')
const editUseLatestRevision = ref(false)
const baselineDetails = ref<string>('')

// Editable kind-specific draft slice (`blog`, `video_demo`, `presentation`)
const draftContent = ref<KindDraftContentPayload>(null)
const kindDraftDirty = ref(false)
const subEditorDirty = ref(false)

// Inline Sharing side-panel state
const shareAudience = ref<EntryAudience>('private')
const shareRight = ref<EntryRight>('view')
const shareUsers = ref<string[]>([])
const baselineSharing = ref<string>('')

const entryId = computed(() => String(route.params.id ?? ''))
const isEditRoute = computed(
  () => route.name === 'knowledge-entry-edit' || route.path.endsWith('/edit'),
)

const kindMod = computed<KnowledgeKindModule>(() =>
  getKnowledgeKindModule(entry.value?.kind ?? 'scenario', registeredKinds.value),
)

const canEdit = computed(() =>
  Boolean(
    entry.value && entry.value.right === 'edit' && auth.hasPermission('knowledge.publish'),
  ),
)
const canManage = computed(() => Boolean(entry.value?.manage))
const canReadUsers = computed(() => auth.hasPermission('user.manage'))
const canManagePlatform = computed(() => auth.hasPermission('knowledge.manage'))

const showEditor = computed(() => canEdit.value && isEditRoute.value && !isPreviewing.value)

const canUse = computed(() =>
  Boolean(
    entry.value &&
      entry.value.kind === 'scenario' &&
      entry.value.status === 'published' &&
      (entry.value.right === 'use' || entry.value.right === 'edit') &&
      auth.hasPermission('topology.edit'),
  ),
)

const canLaunch = computed(() =>
  Boolean(
    entry.value &&
      entry.value.kind === 'scenario' &&
      entry.value.status === 'published' &&
      (entry.value.right === 'use' || entry.value.right === 'edit') &&
      auth.hasPermission('reservation.create'),
  ),
)

const supportsUseRight = computed(() => kindMod.value.supportedRights.includes('use'))
const directorySuggestions = computed(() => directoryUsers.value.map((u) => u.id))

function serializeDetailsSnapshot(snap: DetailsSnapshot): string {
  return JSON.stringify({
    ...snap,
    tags: [...snap.tags],
    products: [...snap.products],
  })
}

function currentDetailsSnapshot(): DetailsSnapshot {
  return {
    title: editTitle.value,
    summary: editSummary.value,
    category: editCategory.value,
    difficulty: editDifficulty.value,
    tags: editTags.value,
    products: editProducts.value,
    changeNote: editChangeNote.value,
    durationMinutes: String(editDurationMinutes.value ?? ''),
    vcpu: String(editVcpu.value ?? '0'),
    memoryMb: String(editMemoryMb.value ?? '0'),
    storageGb: String(editStorageGb.value ?? '0'),
    useLatestRevision: editUseLatestRevision.value,
  }
}

function serializeSharingSnapshot(aud: EntryAudience, r: EntryRight, users: readonly string[]): string {
  return JSON.stringify({ audience: aud, right: r, users: [...users].sort() })
}

function extractInitialDraftContent(detail: EntryView): KindDraftContentPayload {
  if (detail.kind === 'blog') {
    const src = detail.draft?.blog ?? detail.blog
    if (!src) return { cover_asset_id: null, blocks: [] }
    return {
      cover_asset_id: src.cover_asset_id,
      blocks: src.blocks.map((b) => ({
        id: b.id,
        kind: b.kind,
        markdown: b.markdown ?? undefined,
        video: b.video ?? undefined,
        asset_id: b.asset_id ?? undefined,
        title: b.title ?? undefined,
        alt: b.alt ?? undefined,
        caption: b.caption ?? undefined,
      })),
    } satisfies BlogContentPayload
  }
  if (detail.kind === 'video_demo') {
    const src = detail.draft?.video_demo ?? detail.video_demo
    if (!src) return { video: null, poster_asset_id: null, description: '', chapters: [] }
    return {
      video: src.video,
      poster_asset_id: src.poster_asset_id,
      description: src.description,
      chapters: src.chapters.map((c) => ({
        title: c.title,
        timestamp_seconds: c.timestamp_seconds,
      })),
    } satisfies VideoDemoContentPayload
  }
  if (detail.kind === 'presentation') {
    const src = detail.draft?.presentation ?? detail.presentation
    if (!src) {
      return {
        deck_asset_id: null,
        pdf_asset_id: null,
        outline: { slide_count: 0, slides: [], thumbnail_asset_id: null },
      }
    }
    return {
      deck_asset_id: src.deck_asset_id,
      pdf_asset_id: src.pdf_asset_id,
      outline: {
        slide_count: src.outline.slide_count,
        slides: src.outline.slides.map((s) => ({
          number: s.number,
          title: s.title,
          notes: s.notes,
        })),
        thumbnail_asset_id: src.outline.thumbnail_asset_id,
      },
    } satisfies PresentationContentPayload
  }
  return null
}

function hydrateFormsFromEntry(detail: EntryView) {
  const src = detail.draft ?? detail
  editTitle.value = src.title
  editSummary.value = src.summary
  editCategory.value = src.category
  editDifficulty.value = (
    ['beginner', 'intermediate', 'advanced', 'expert'].includes(src.difficulty)
      ? src.difficulty
      : 'intermediate'
  ) as DifficultyLevel
  editTags.value = [...src.tags]
  editProducts.value = [...src.products]
  editChangeNote.value = src.change_note
  editDurationMinutes.value =
    src.estimated_duration_minutes !== null ? String(src.estimated_duration_minutes) : ''
  editVcpu.value = String(src.estimated_resources.vcpu)
  editMemoryMb.value = String(src.estimated_resources.memory_mb)
  editStorageGb.value = String(src.estimated_resources.storage_gb)
  editUseLatestRevision.value = false
  baselineDetails.value = serializeDetailsSnapshot(currentDetailsSnapshot())

  draftContent.value = extractInitialDraftContent(detail)
  kindDraftDirty.value = false
  subEditorDirty.value = false
  detailsErrors.value = {}

  shareAudience.value = detail.sharing.audience
  shareRight.value = detail.sharing.right
  shareUsers.value = [...detail.sharing.users]
  baselineSharing.value = serializeSharingSnapshot(
    shareAudience.value,
    shareRight.value,
    shareUsers.value,
  )
  sharingErrors.value = {}
}

const detailsDirty = computed(
  () =>
    canEdit.value &&
    isEditRoute.value &&
    Boolean(baselineDetails.value) &&
    serializeDetailsSnapshot(currentDetailsSnapshot()) !== baselineDetails.value,
)

const sharingDirty = computed(
  () =>
    canManage.value &&
    Boolean(baselineSharing.value) &&
    serializeSharingSnapshot(shareAudience.value, shareRight.value, shareUsers.value) !==
      baselineSharing.value,
)

const hasUnsavedChanges = computed(
  () =>
    !bypassLeaveGuard.value &&
    Boolean(entry.value) &&
    (detailsDirty.value ||
      (canEdit.value && kindDraftDirty.value) ||
      (canEdit.value && subEditorDirty.value) ||
      sharingDirty.value),
)

watch(shareAudience, (nextAud) => {
  if (nextAud === 'private') {
    shareRight.value = 'view'
  } else if (nextAud === 'platform' && shareRight.value === 'edit') {
    shareRight.value = supportsUseRight.value ? 'use' : 'view'
  }
})

function onBeforeUnload(e: BeforeUnloadEvent) {
  if (!hasUnsavedChanges.value) return
  e.preventDefault()
  e.returnValue = ''
}

onMounted(() => {
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
})

async function confirmDiscardUnsaved(): Promise<boolean> {
  if (!hasUnsavedChanges.value) return true
  const decision = await confirm({
    title: 'Discard unsaved changes?',
    message: 'You have unsaved changes in this entry workspace. Leave without saving?',
    confirmLabel: 'Discard changes',
    cancelLabel: 'Keep editing',
    tone: 'danger',
  })
  return decision.confirmed
}

onBeforeRouteLeave(async () => {
  return confirmDiscardUnsaved()
})

onBeforeRouteUpdate(async (to, from) => {
  if (to.params.id !== from.params.id || to.path !== from.path) {
    return confirmDiscardUnsaved()
  }
  return true
})

const activeMetadataSource = computed(() => {
  if (isEditRoute.value && canEdit.value) {
    return {
      title: editTitle.value || entry.value?.title || '',
      summary: editSummary.value,
      category: editCategory.value,
      difficulty: editDifficulty.value,
      tags: editTags.value,
      products: editProducts.value,
      change_note: editChangeNote.value,
      author: entry.value?.draft?.author ?? entry.value?.author ?? '',
      published_at: entry.value?.published_at ?? null,
      revision_digest: entry.value?.revision_digest ?? null,
    }
  }
  return selectedVersionData.value ?? entry.value
})

const displayedTitle = computed(() => activeMetadataSource.value?.title ?? entry.value?.title ?? '')
const displayedSummary = computed(() => activeMetadataSource.value?.summary ?? '')
const displayedCategory = computed(() => activeMetadataSource.value?.category ?? '')
const displayedDifficulty = computed(() =>
  String(activeMetadataSource.value?.difficulty ?? 'intermediate'),
)
const displayedTags = computed(() => activeMetadataSource.value?.tags ?? [])
const displayedProducts = computed(() => activeMetadataSource.value?.products ?? [])
const displayedChangeNote = computed(() => activeMetadataSource.value?.change_note ?? '')
const displayedAuthor = computed(
  () => selectedVersionData.value?.author ?? entry.value?.author ?? '',
)
const displayedPublishedAt = computed(
  () => selectedVersionData.value?.published_at ?? entry.value?.published_at ?? '',
)
const displayedDigest = computed(
  () => selectedVersionData.value?.revision_digest ?? entry.value?.revision_digest ?? '',
)

/** Synthesize a reader-compatible `EntryView` during live `Preview` in `/knowledge/:id/edit`. */
const renderedEntryForMain = computed<EntryView | null>(() => {
  if (!entry.value) return null
  if (!isEditRoute.value || !isPreviewing.value || !canEdit.value) {
    return entry.value
  }
  const base = entry.value
  let previewBlog: BlogContentView | null | undefined = base.blog
  let previewVd: VideoDemoContentView | null | undefined = base.video_demo

  if (base.kind === 'blog' && draftContent.value && 'blocks' in draftContent.value) {
    const bp = draftContent.value as BlogContentPayload
    previewBlog = {
      cover_asset_id: bp.cover_asset_id ?? null,
      blocks: (bp.blocks ?? []).map((b, idx) => ({
        id: b.id || `preview_${idx + 1}`,
        kind: b.kind,
        markdown: b.markdown ?? null,
        html: b.kind === 'text' ? renderSafeMarkdown(b.markdown ?? '') : null,
        video: b.video
          ? { kind: b.video.kind, url: b.video.url ?? null, asset_id: b.video.asset_id ?? null }
          : null,
        asset_id: b.asset_id ?? null,
        title: b.title ?? null,
        alt: b.alt ?? null,
        caption: b.caption ?? null,
      })),
    }
  } else if (base.kind === 'video_demo' && draftContent.value && 'chapters' in draftContent.value) {
    const vp = draftContent.value as VideoDemoContentPayload
    previewVd = {
      video: vp.video
        ? { kind: vp.video.kind, url: vp.video.url ?? null, asset_id: vp.video.asset_id ?? null }
        : null,
      poster_asset_id: vp.poster_asset_id ?? null,
      description: vp.description ?? '',
      description_html: renderSafeMarkdown(vp.description ?? ''),
      chapters: vp.chapters ?? [],
    }
  }

  return {
    ...base,
    title: editTitle.value.trim() || base.title,
    summary: editSummary.value,
    category: editCategory.value,
    difficulty: editDifficulty.value,
    tags: [...editTags.value],
    products: [...editProducts.value],
    change_note: editChangeNote.value,
    blog: previewBlog,
    video_demo: previewVd,
  }
})

const knownTags = computed(() => {
  const s = new Set<string>(entry.value?.tags ?? [])
  for (const t of editTags.value) s.add(t)
  return Array.from(s).sort()
})

const knownProducts = computed(() => {
  const s = new Set<string>(entry.value?.products ?? [])
  for (const p of editProducts.value) s.add(p)
  return Array.from(s).sort()
})

const knownCategories = computed(() => {
  const s = new Set<string>()
  if (entry.value?.category) s.add(entry.value.category)
  if (editCategory.value) s.add(editCategory.value)
  return Array.from(s).sort()
})

const hasInstancesRoute = computed(() =>
  router.getRoutes().some((r) => r.path === '/instances/:id' || r.path.startsWith('/instances')),
)

async function loadEntryDetail(backgroundRefresh = false) {
  const id = entryId.value
  if (!id) return
  const isSameEntryRefresh = backgroundRefresh && entry.value?.id === id
  if (!isSameEntryRefresh) {
    loading.value = true
  }
  notFound.value = false
  pageError.value = null
  actionError.value = null
  try {
    const [detail, verRes] = await Promise.all([
      knowledgeApi.getEntry(id),
      knowledgeApi.listVersions(id),
    ])
    entry.value = detail
    versions.value = verRes.items
    selectedVersionNumber.value = detail.version > 0 ? detail.version : (verRes.items[verRes.items.length - 1]?.number ?? 0)
    selectedVersionData.value =
      verRes.items.find((v) => v.number === selectedVersionNumber.value) ?? null
    hydrateFormsFromEntry(detail)

    if (route.query.action === 'launch' && detail.kind === 'scenario') {
      launchModalOpen.value = true
    }

    if (canReadUsers.value && detail.manage) {
      knowledgeApi
        .listUsers()
        .then((res) => {
          directoryUsers.value = res.items
        })
        .catch(() => {
          directoryUsers.value = []
        })
    }
  } catch (err) {
    entry.value = null
    versions.value = []
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
    } else {
      pageError.value =
        err instanceof ApiError
          ? err
          : { code: 'entry_load_failed', message: err instanceof Error ? err.message : String(err) }
    }
  } finally {
    loading.value = false
  }
}

watch(
  () => [entryId.value, auth.state.activeTenant] as const,
  () => {
    launchedResult.value = null
    isPreviewing.value = false
    void loadEntryDetail()
  },
  { immediate: true },
)

watch(
  () => route.path,
  () => {
    isPreviewing.value = false
  },
)

function onDraftContentUpdate(next: KindDraftContentPayload) {
  draftContent.value = next
  kindDraftDirty.value = true
}

function validateEditableDetails() {
  const errs: FieldErrorMap = {}
  if (!editTitle.value.trim()) {
    errs.title = { code: 'title_blank', message: 'Title is required.' }
  }
  const cat = editCategory.value.trim().toLowerCase()
  if (!cat || !TAG_PATTERN.test(cat)) {
    errs.category = {
      code: 'category_invalid',
      message: 'Category must match lowercase slug format (a-z, 0-9, ., _, -).',
    }
  }
  const tagCheck = validateTagList(editTags.value)
  if (tagCheck.invalid.length > 0) {
    errs.tags = {
      code: 'tag_invalid',
      message: `Invalid tag(s): ${tagCheck.invalid.join(', ')}`,
    }
  }
  const prodCheck = validateTagList(editProducts.value)
  if (prodCheck.invalid.length > 0) {
    errs.products = {
      code: 'product_invalid',
      message: `Invalid product(s): ${prodCheck.invalid.join(', ')}`,
    }
  }

  let parsedDuration: number | null = null
  const durRaw = String(editDurationMinutes.value ?? '').trim()
  if (durRaw) {
    const num = Number.parseInt(durRaw, 10)
    if (!Number.isInteger(num) || num < 1 || num > 100_000) {
      errs.estimated_duration_minutes = {
        code: 'duration_invalid',
        message: 'Duration must be a whole number of minutes (1–100,000) or blank.',
      }
    } else {
      parsedDuration = num
    }
  }

  detailsErrors.value = errs
  if (Object.keys(errs).length > 0) return null

  return {
    title: editTitle.value.trim(),
    summary: editSummary.value.trim(),
    category: cat,
    tags: tagCheck.valid,
    products: prodCheck.valid,
    difficulty: editDifficulty.value,
    estimated_duration_minutes: parsedDuration,
    estimated_resources: {
      vcpu: Math.max(0, Math.trunc(Number(editVcpu.value) || 0)),
      memory_mb: Math.max(0, Math.trunc(Number(editMemoryMb.value) || 0)),
      storage_gb: Math.max(0, Math.trunc(Number(editStorageGb.value) || 0)),
    },
    change_note: editChangeNote.value.trim(),
  }
}

async function handleSaveDraft(): Promise<EntryView | null> {
  if (!entry.value || !kindMod.value.supportsDraft || savingDraft.value) return null
  const validated = validateEditableDetails()
  if (!validated) return null

  savingDraft.value = true
  actionError.value = null
  try {
    const updated = await knowledgeApi.saveDraft(entry.value.id, {
      ...validated,
      blog:
        entry.value.kind === 'blog' ? (draftContent.value as BlogContentPayload | null) : undefined,
      video_demo:
        entry.value.kind === 'video_demo'
          ? (draftContent.value as VideoDemoContentPayload | null)
          : undefined,
      presentation:
        entry.value.kind === 'presentation'
          ? (draftContent.value as PresentationContentPayload | null)
          : undefined,
      expected_revision: entry.value.revision,
    })
    entry.value = updated
    hydrateFormsFromEntry(updated)
    toasts.success(`Draft saved for "${updated.title}".`)
    return updated
  } catch (err) {
    const extracted = extractFieldErrorsFromApiError(err)
    detailsErrors.value = extracted
    if (extracted.general) {
      actionError.value = { code: extracted.general.code, message: extracted.general.message }
    }
    return null
  } finally {
    savingDraft.value = false
  }
}

async function handleWorkspacePublish() {
  if (!entry.value || publishing.value || savingDraft.value) return
  const validated = validateEditableDetails()
  if (!validated) return

  publishing.value = true
  actionError.value = null
  try {
    let updated: EntryView
    if (kindMod.value.supportsDraft) {
      let current = entry.value
      if (
        detailsDirty.value ||
        kindDraftDirty.value ||
        (!current.draft && !current.has_unpublished_draft)
      ) {
        current = await knowledgeApi.saveDraft(current.id, {
          ...validated,
          blog:
            current.kind === 'blog' ? (draftContent.value as BlogContentPayload | null) : undefined,
          video_demo:
            current.kind === 'video_demo'
              ? (draftContent.value as VideoDemoContentPayload | null)
              : undefined,
          presentation:
            current.kind === 'presentation'
              ? (draftContent.value as PresentationContentPayload | null)
              : undefined,
          expected_revision: current.revision,
        })
        entry.value = current
      }
      updated = await knowledgeApi.publishDraft(current.id, {
        change_note: validated.change_note || null,
        expected_version: current.version,
        expected_revision: current.revision,
      })
    } else {
      updated = await knowledgeApi.publishNewVersion(entry.value.id, {
        ...validated,
        use_latest: editUseLatestRevision.value,
        expected_version: entry.value.version,
      })
    }

    entry.value = updated
    const verRes = await knowledgeApi.listVersions(updated.id)
    versions.value = verRes.items
    selectedVersionNumber.value = updated.version
    selectedVersionData.value = verRes.items.find((v) => v.number === updated.version) ?? null
    hydrateFormsFromEntry(updated)
    isPreviewing.value = false
    toasts.success(`Published "${updated.title}" (v${updated.version}).`)

    if (isEditRoute.value) {
      bypassLeaveGuard.value = true
      await router.push(`/knowledge/${updated.id}`)
      bypassLeaveGuard.value = false
    }
  } catch (err) {
    const extracted = extractFieldErrorsFromApiError(err)
    detailsErrors.value = extracted
    if (extracted.general) {
      actionError.value = { code: extracted.general.code, message: extracted.general.message }
    }
  } finally {
    publishing.value = false
  }
}

async function handleSaveInlineSharing() {
  if (!entry.value || !canManage.value || savingSharing.value) return
  sharingErrors.value = {}

  const normalized = normalizeSharingPayload(
    shareAudience.value,
    shareRight.value,
    shareUsers.value,
    kindMod.value.supportedRights,
  )
  if (!normalized.ok) {
    sharingErrors.value = {
      [normalized.field]: { code: normalized.code, message: normalized.error },
    }
    return
  }

  savingSharing.value = true
  actionError.value = null
  try {
    const updated = await knowledgeApi.updateSharing(entry.value.id, normalized.payload)
    entry.value = updated
    shareAudience.value = updated.sharing.audience
    shareRight.value = updated.sharing.right
    shareUsers.value = [...updated.sharing.users]
    baselineSharing.value = serializeSharingSnapshot(
      shareAudience.value,
      shareRight.value,
      shareUsers.value,
    )
    toasts.success(`Sharing updated to "${updated.sharing.audience}" (${updated.sharing.right}).`)
  } catch (err) {
    sharingErrors.value = extractFieldErrorsFromApiError(err)
  } finally {
    savingSharing.value = false
  }
}

async function handleDeleteDraft() {
  if (!entry.value || entry.value.status !== 'draft' || statusMutating.value) return
  const decision = await confirm({
    title: 'Delete Draft Entry',
    message: `Permanently delete draft "${entry.value.title}"? Uploaded draft assets will be removed and their tenant quota freed.`,
    confirmLabel: 'Delete Draft',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  statusMutating.value = true
  actionError.value = null
  try {
    await knowledgeApi.deleteDraft(entry.value.id, entry.value.revision)
    toasts.info(`Draft "${entry.value.title}" deleted.`)
    bypassLeaveGuard.value = true
    await router.push('/knowledge')
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'delete_draft_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    statusMutating.value = false
    bypassLeaveGuard.value = false
  }
}

async function selectVersionNumber(num: number) {
  if (!entry.value || !Number.isFinite(num) || num < 1) return
  selectedVersionNumber.value = num
  const cached = versions.value.find((v) => v.number === num)
  if (cached) {
    selectedVersionData.value = cached
    return
  }
  try {
    selectedVersionData.value = await knowledgeApi.getVersion(entry.value.id, num)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'version_load_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function onVersionSelect(event: Event) {
  const num = Number.parseInt((event.target as HTMLSelectElement).value, 10)
  await selectVersionNumber(num)
}

async function handleUseScenario() {
  if (!entry.value || usingScenario.value) return
  usingScenario.value = true
  actionError.value = null
  try {
    const used = await knowledgeApi.useEntry(entry.value.id, {})
    toasts.success(`Scenario copy "${used.title}" (${used.scenario_id}) created.`)
    await router.push(`/designer/${used.scenario_id}`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'use_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    usingScenario.value = false
  }
}

async function handleUnpublish() {
  if (!entry.value || statusMutating.value) return
  const decision = await confirm({
    title: 'Unpublish Knowledge Center Entry',
    message: `Unpublish "${entry.value.title}"? It will be hidden from readers and new use; existing scenario copies and their recorded origin remain intact.`,
    confirmLabel: 'Unpublish Entry',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  statusMutating.value = true
  actionError.value = null
  try {
    const updated = await knowledgeApi.unpublishEntry(entry.value.id)
    entry.value = updated
    toasts.warning(`"${updated.title}" is now unpublished.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'unpublish_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    statusMutating.value = false
  }
}

async function handleRepublish() {
  if (!entry.value || statusMutating.value) return
  statusMutating.value = true
  actionError.value = null
  try {
    const updated = await knowledgeApi.republishEntry(entry.value.id)
    entry.value = updated
    toasts.success(`"${updated.title}" is republished.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'republish_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    statusMutating.value = false
  }
}

function onSharingUpdated(updated: EntryView) {
  entry.value = updated
  shareAudience.value = updated.sharing.audience
  shareRight.value = updated.sharing.right
  shareUsers.value = [...updated.sharing.users]
  baselineSharing.value = serializeSharingSnapshot(
    shareAudience.value,
    shareRight.value,
    shareUsers.value,
  )
  shareModalOpen.value = false
}

async function onNewVersionPublished(updated: EntryView) {
  entry.value = updated
  newVersionModalOpen.value = false
  await loadEntryDetail()
}

function onLaunched(res: LaunchEntryResponse) {
  launchedResult.value = res
  launchModalOpen.value = false
}

function onNeedsApproval(scenarioId: string) {
  launchModalOpen.value = false
  void router.push(`/designer/${scenarioId}`)
}

function formatAudienceSummary(e: EntryView): string {
  if (e.sharing.audience === 'private') return 'Private'
  if (e.sharing.audience === 'users') {
    return `Users (${e.sharing.users.join(', ')}) · ${e.sharing.right}`
  }
  return `${e.sharing.audience} · ${e.sharing.right}`
}

function statusLabel(status: string): string {
  if (status === 'draft') return 'Draft'
  if (status === 'published') return 'Published'
  return 'Unpublished'
}

function statusTone(status: string): 'neutral' | 'success' | 'warning' {
  if (status === 'published') return 'success'
  if (status === 'draft') return 'neutral'
  return 'warning'
}

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toISOString().replace('T', ' ').slice(0, 19) + ' UTC'
}
</script>

<template>
  <div class="kc-page" data-testid="knowledge-entry-view">
    <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
      <RouterLink to="/knowledge" class="kc-breadcrumb" data-testid="kc-back-link">
        <ShellIcon name="chevron-left" :size="15" />
        Knowledge Center
      </RouterLink>
      <span v-if="entry" aria-hidden="true" style="color: var(--cr-ink-muted)">/</span>
      <span v-if="entry" style="font-size: 13px; font-weight: 600; color: var(--cr-ink)">
        {{ displayedTitle }}
      </span>
    </div>

    <LoadingState v-if="loading" />

    <!-- Identical 404 screen for missing OR out-of-audience/out-of-tenant entries (Invariant 16) -->
    <div v-else-if="notFound" class="cr-card" data-testid="kc-entry-not-found">
      <EmptyState
        title="Library entry not found"
        description="The requested Knowledge Center entry does not exist or is not available in your scope."
      >
        <RouterLink to="/knowledge" class="cr-btn cr-btn-primary" style="margin-top: 8px">
          Return to Knowledge Center
        </RouterLink>
      </EmptyState>
    </div>

    <ErrorBanner v-else-if="pageError" :error="pageError" retryable @retry="() => loadEntryDetail()" />

    <template v-else-if="entry && renderedEntryForMain">
      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        dismissible
        @dismiss="actionError = null"
      />

      <!-- Launched instance confirmation banner -->
      <div
        v-if="launchedResult"
        class="cr-banner cr-banner-info"
        style="align-items: center; justify-content: space-between; flex-wrap: wrap"
        data-testid="launched-instance-banner"
      >
        <div style="display: flex; flex-direction: column; gap: 3px">
          <strong>
            Instance launched:
            <code class="kc-mono">{{ launchedResult.instance.id }}</code>
          </strong>
          <span>
            State: <strong>{{ launchedResult.instance.state }}</strong> · Scenario copy:
            <code class="kc-mono">{{ launchedResult.instance.scenario_id }}</code> · Job:
            <code class="kc-mono">{{ launchedResult.job.id }}</code>
          </span>
        </div>
        <div style="display: flex; gap: 8px">
          <RouterLink
            v-if="hasInstancesRoute"
            :to="`/instances/${launchedResult.instance.id}`"
            class="cr-btn cr-btn-sm cr-btn-primary"
            data-testid="launched-view-instance-link"
          >
            Open Instance
          </RouterLink>
          <RouterLink
            :to="`/designer/${launchedResult.instance.scenario_id}`"
            class="cr-btn cr-btn-sm"
            data-testid="launched-open-copy-link"
          >
            Open Copy in Designer
          </RouterLink>
        </div>
      </div>

      <!-- Unified Entry Workspace Header -->
      <header class="kc-detail-hero" data-testid="workspace-header">
        <div class="kc-hero-top">
          <div style="min-width: 0; flex: 1">
            <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px">
              <span class="kc-kind-badge" data-testid="entry-kind-badge">
                <ShellIcon :name="kindMod.icon" :size="13" />
                {{ kindMod.badgeLabel }}
              </span>

              <StatusBadge
                :status="entry.status"
                :tone="statusTone(entry.status)"
                :label="statusLabel(entry.status)"
                data-testid="entry-status-badge"
              />

              <span class="kc-chip kc-mono" data-testid="entry-version-badge">
                {{ entry.version > 0 ? `v${selectedVersionNumber || entry.version}` : 'v0 (Draft)' }}
              </span>

              <span v-if="entry.has_unpublished_draft" class="kc-chip" data-testid="entry-staged-draft-badge">
                Unpublished draft edits
              </span>

              <span v-if="hasUnsavedChanges" class="kc-chip" data-testid="entry-dirty-indicator">
                Unsaved changes
              </span>

              <StatusBadge
                :status="entry.sharing.audience"
                tone="neutral"
                :label="formatAudienceSummary(entry)"
                :dot="false"
                data-testid="entry-audience-badge"
              />

              <span class="kc-chip" data-testid="entry-caller-right">
                Your right: {{ entry.right }}
              </span>
            </div>

            <h1 style="margin: 0 0 6px; font-size: 22px; font-weight: 700" data-testid="entry-title">
              {{ displayedTitle }}
            </h1>
            <p
              v-if="displayedSummary"
              style="margin: 0; color: var(--cr-ink-secondary); font-size: 14px; line-height: 1.5"
            >
              {{ displayedSummary }}
            </p>
          </div>

          <div class="kc-hero-actions">
            <button
              v-if="canUse"
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="usingScenario"
              data-testid="entry-use-btn"
              @click="handleUseScenario"
            >
              <ShellIcon name="designer" :size="15" />
              {{ usingScenario ? 'Copying…' : 'Use this scenario' }}
            </button>

            <button
              v-if="canLaunch"
              type="button"
              class="cr-btn cr-btn-primary"
              data-testid="entry-launch-btn"
              @click="launchModalOpen = true"
            >
              <ShellIcon name="runs" :size="15" />
              Launch
            </button>

            <template v-if="canEdit && isEditRoute">
              <button
                type="button"
                class="cr-btn"
                :disabled="!kindMod.supportsDraft || savingDraft || publishing"
                :title="
                  kindMod.supportsDraft
                    ? 'Save working draft'
                    : 'Scenario entries publish directly as immutable versions'
                "
                data-testid="workspace-save-draft-btn"
                @click="handleSaveDraft"
              >
                {{ savingDraft ? 'Saving…' : 'Save draft' }}
              </button>

              <button
                type="button"
                class="cr-btn"
                :aria-pressed="isPreviewing"
                data-testid="workspace-preview-btn"
                @click="isPreviewing = !isPreviewing"
              >
                {{ isPreviewing ? 'Back to editor' : 'Preview' }}
              </button>

              <button
                type="button"
                class="cr-btn cr-btn-primary"
                :disabled="publishing || savingDraft"
                data-testid="workspace-publish-btn"
                @click="handleWorkspacePublish"
              >
                {{ publishing ? 'Publishing…' : 'Publish' }}
              </button>
            </template>

            <template v-else-if="canEdit">
              <RouterLink
                :to="`/knowledge/${entry.id}/edit`"
                class="cr-btn"
                data-testid="workspace-edit-btn"
              >
                Edit
              </RouterLink>

              <button
                v-if="entry.status !== 'draft'"
                type="button"
                class="cr-btn"
                data-testid="entry-new-version-btn"
                @click="newVersionModalOpen = true"
              >
                <ShellIcon name="plus" :size="15" />
                New Version
              </button>
            </template>

            <button
              v-if="canManage"
              type="button"
              class="cr-btn"
              data-testid="entry-share-btn"
              @click="shareModalOpen = true"
            >
              <ShellIcon name="users" :size="15" />
              Share
            </button>

            <button
              v-if="canManage && entry.status === 'published'"
              type="button"
              class="cr-btn cr-btn-danger"
              :disabled="statusMutating"
              data-testid="entry-unpublish-btn"
              @click="handleUnpublish"
            >
              Unpublish
            </button>

            <button
              v-if="canManage && entry.status === 'unpublished'"
              type="button"
              class="cr-btn"
              :disabled="statusMutating"
              data-testid="entry-republish-btn"
              @click="handleRepublish"
            >
              Republish
            </button>

            <button
              v-if="canManage && entry.status === 'draft'"
              type="button"
              class="cr-btn cr-btn-danger"
              :disabled="statusMutating"
              data-testid="workspace-delete-draft-btn"
              @click="handleDeleteDraft"
            >
              Delete draft
            </button>
          </div>
        </div>
      </header>

      <!-- Unified Workspace Grid: Main Reader/Editor + Side Panel (Details, Sharing, Versions) -->
      <div class="kc-workspace-grid">
        <div class="kc-workspace-main" data-testid="workspace-main-area">
          <component
            :is="showEditor ? kindMod.editor : kindMod.reader"
            :entry="renderedEntryForMain"
            :selected-version="selectedVersionData"
            :versions="versions"
            :draft-content="draftContent"
            :can-edit="canEdit"
            :can-manage="canManage"
            :can-use="canUse"
            :can-launch="canLaunch"
            @update:draft-content="onDraftContentUpdate"
            @dirty="(d: boolean) => (subEditorDirty = d)"
            @entry-updated="(updated: EntryView) => (entry = updated)"
            @refresh="loadEntryDetail(true)"
          />
        </div>

        <aside class="kc-workspace-sidebar" aria-label="Entry details, sharing, and versions">
          <!-- Side Panel 1: Details -->
          <section class="cr-card kc-side-card" data-testid="workspace-details-panel">
            <h2 class="kc-side-heading">Details</h2>

            <template v-if="showEditor">
              <FormField
                v-slot="{ id, describedby, invalid }"
                label="Title"
                required
                :error="detailsErrors.title?.message"
                :code="detailsErrors.title?.code"
              >
                <input
                  :id="id"
                  v-model="editTitle"
                  type="text"
                  maxlength="200"
                  required
                  class="cr-input"
                  :class="{ invalid }"
                  :aria-describedby="describedby"
                  data-testid="workspace-title-input"
                />
              </FormField>

              <FormField
                v-slot="{ id, describedby, invalid }"
                label="Summary"
                :error="detailsErrors.summary?.message"
                :code="detailsErrors.summary?.code"
              >
                <textarea
                  :id="id"
                  v-model="editSummary"
                  rows="3"
                  maxlength="2000"
                  class="cr-textarea"
                  :class="{ invalid }"
                  :aria-describedby="describedby"
                  data-testid="workspace-summary-input"
                />
              </FormField>

              <CategoryPicker
                :model-value="editCategory"
                :categories="knownCategories"
                :error="detailsErrors.category?.message"
                :code="detailsErrors.category?.code"
                select-test-id="workspace-category-select"
                new-input-test-id="workspace-category-new-input"
                @update:model-value="(val) => (editCategory = val)"
              />

              <FormField
                v-slot="{ id, describedby }"
                label="Difficulty"
                :error="detailsErrors.difficulty?.message"
                :code="detailsErrors.difficulty?.code"
              >
                <select
                  :id="id"
                  v-model="editDifficulty"
                  class="cr-select"
                  :aria-describedby="describedby"
                  data-testid="workspace-difficulty-select"
                >
                  <option value="beginner">Beginner</option>
                  <option value="intermediate">Intermediate</option>
                  <option value="advanced">Advanced</option>
                  <option value="expert">Expert</option>
                </select>
              </FormField>

              <FormField
                v-slot="{ id }"
                label="Tags"
                help="Type a slug and press Enter or comma."
                :error="detailsErrors.tags?.message"
                :code="detailsErrors.tags?.code"
              >
                <div style="width: 100%" data-testid="workspace-tags-field">
                  <TagInput
                    :input-id="id"
                    :model-value="editTags"
                    :suggestions="knownTags"
                    label="Tags"
                    :max="20"
                    placeholder="e.g. waf, ips"
                    @update:model-value="(next) => (editTags = next.map((t) => t.toLowerCase()))"
                  />
                </div>
              </FormField>

              <FormField
                v-slot="{ id }"
                label="Demonstrated products"
                help="Type a product slug and press Enter or comma."
                :error="detailsErrors.products?.message"
                :code="detailsErrors.products?.code"
              >
                <div style="width: 100%" data-testid="workspace-products-field">
                  <TagInput
                    :input-id="id"
                    :model-value="editProducts"
                    :suggestions="knownProducts"
                    label="Demonstrated products"
                    :max="20"
                    placeholder="e.g. acme-ngfw"
                    @update:model-value="(next) => (editProducts = next.map((p) => p.toLowerCase()))"
                  />
                </div>
              </FormField>

              <template v-if="entry.kind === 'scenario'">
                <div class="kc-form-grid-2">
                  <FormField
                    v-slot="{ id, describedby, invalid }"
                    label="Duration (minutes)"
                    :error="detailsErrors.estimated_duration_minutes?.message"
                    :code="detailsErrors.estimated_duration_minutes?.code"
                  >
                    <input
                      :id="id"
                      v-model="editDurationMinutes"
                      type="number"
                      min="1"
                      max="100000"
                      class="cr-input"
                      :class="{ invalid }"
                      :aria-describedby="describedby"
                      data-testid="workspace-duration-input"
                    />
                  </FormField>

                  <FormField v-slot="{ id, describedby }" label="vCPU (cores)">
                    <input
                      :id="id"
                      v-model="editVcpu"
                      type="number"
                      min="0"
                      class="cr-input"
                      :aria-describedby="describedby"
                      data-testid="workspace-vcpu-input"
                    />
                  </FormField>
                </div>

                <div class="kc-form-grid-2">
                  <FormField v-slot="{ id, describedby }" label="Memory (MB)">
                    <input
                      :id="id"
                      v-model="editMemoryMb"
                      type="number"
                      min="0"
                      class="cr-input"
                      :aria-describedby="describedby"
                      data-testid="workspace-memory-input"
                    />
                  </FormField>

                  <FormField v-slot="{ id, describedby }" label="Storage (GB)">
                    <input
                      :id="id"
                      v-model="editStorageGb"
                      type="number"
                      min="0"
                      class="cr-input"
                      :aria-describedby="describedby"
                      data-testid="workspace-storage-input"
                    />
                  </FormField>
                </div>

                <label
                  v-if="entry.source_scenario_id"
                  :for="latestCheckboxId"
                  class="cr-checkbox-row"
                  style="margin-bottom: 12px"
                >
                  <input
                    :id="latestCheckboxId"
                    v-model="editUseLatestRevision"
                    type="checkbox"
                    data-testid="workspace-use-latest-checkbox"
                  />
                  <span>Re-snapshot source scenario latest approved revision</span>
                </label>
              </template>

              <FormField
                v-slot="{ id, describedby, invalid }"
                label="Change note"
                help="Recorded when publishing the version."
                :error="detailsErrors.change_note?.message"
                :code="detailsErrors.change_note?.code"
              >
                <input
                  :id="id"
                  v-model="editChangeNote"
                  type="text"
                  maxlength="1000"
                  class="cr-input"
                  :class="{ invalid }"
                  :aria-describedby="describedby"
                  data-testid="workspace-change-note-input"
                />
              </FormField>
            </template>

            <template v-else>
              <div class="kc-chip-row" style="margin-bottom: 10px">
                <span class="kc-chip kc-chip-category">{{ displayedCategory }}</span>
                <StatusBadge :status="displayedDifficulty" tone="info" :dot="false" />
              </div>

              <div v-if="displayedProducts.length > 0 || displayedTags.length > 0" class="kc-chip-row" style="margin-bottom: 12px">
                <span
                  v-for="prod in displayedProducts"
                  :key="`p-${prod}`"
                  class="kc-chip kc-chip-product"
                >
                  Product: {{ prod }}
                </span>
                <span v-for="tg in displayedTags" :key="`t-${tg}`" class="kc-chip">#{{ tg }}</span>
              </div>

              <div class="kc-side-dl" data-testid="entry-origin-lineage">
                <div class="kc-meta-cell">
                  <span class="kc-meta-label">Entry ID &amp; Tenant</span>
                  <span class="kc-meta-value kc-mono">{{ entry.id }} · {{ entry.tenant }}</span>
                </div>

                <div class="kc-meta-cell">
                  <span class="kc-meta-label">Owner &amp; Author</span>
                  <span class="kc-meta-value">
                    {{ entry.owner }}
                    <template v-if="entry.version > 0">
                      (v{{ selectedVersionNumber }} by {{ displayedAuthor }})
                    </template>
                  </span>
                </div>

                <div v-if="displayedDigest" class="kc-meta-cell">
                  <span class="kc-meta-label">Pinned Revision Digest</span>
                  <span
                    class="kc-meta-value kc-mono"
                    :title="displayedDigest"
                    data-testid="entry-revision-digest"
                  >
                    {{ displayedDigest }}
                  </span>
                </div>

                <div
                  v-if="entry.source_scenario_id"
                  class="kc-meta-cell"
                  data-testid="entry-source-provenance"
                >
                  <span class="kc-meta-label">Origin Scenario &amp; Revision</span>
                  <span class="kc-meta-value kc-mono">
                    {{ entry.source_scenario_id }} / {{ entry.source_revision_id ?? '—' }}
                  </span>
                </div>

                <div
                  v-if="
                    entry.kind === 'scenario' ||
                    entry.estimated_resources.vcpu > 0 ||
                    entry.estimated_duration_minutes
                  "
                  class="kc-meta-cell"
                >
                  <span class="kc-meta-label">Estimated Resources</span>
                  <span class="kc-meta-value">
                    {{ entry.estimated_resources.vcpu }} vCPU ·
                    {{ entry.estimated_resources.memory_mb }} MB ·
                    {{ entry.estimated_resources.storage_gb }} GB
                    <template v-if="entry.estimated_duration_minutes">
                      · {{ entry.estimated_duration_minutes }} min
                    </template>
                  </span>
                </div>

                <div class="kc-meta-cell">
                  <span class="kc-meta-label">Version Note &amp; Published</span>
                  <span class="kc-meta-value">
                    {{ displayedChangeNote || '—' }} ({{ formatDate(displayedPublishedAt) }})
                  </span>
                </div>
              </div>

              <div
                v-if="entry.related_entries && entry.related_entries.length > 0"
                style="margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--cr-border)"
                data-testid="workspace-related-entries"
              >
                <div class="kc-meta-label" style="margin-bottom: 6px">Related Entries</div>
                <ul style="list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px">
                  <li v-for="rel in entry.related_entries" :key="rel.id">
                    <RouterLink :to="`/knowledge/${rel.id}`" class="kc-card-title-link" style="font-size: 13px">
                      {{ rel.title }}
                    </RouterLink>
                    <span class="kc-chip" style="margin-left: 6px">{{ rel.kind }}</span>
                  </li>
                </ul>
              </div>
            </template>
          </section>

          <!-- Side Panel 2: Sharing -->
          <section class="cr-card kc-side-card" data-testid="workspace-sharing-panel">
            <h2 class="kc-side-heading">Sharing</h2>

            <template v-if="canManage">
              <FormField
                v-slot="{ id, describedby, invalid }"
                label="Audience"
                :error="sharingErrors.audience?.message"
                :code="sharingErrors.audience?.code"
              >
                <select
                  :id="id"
                  v-model="shareAudience"
                  class="cr-select"
                  :class="{ invalid }"
                  :aria-describedby="describedby"
                  data-testid="workspace-audience-select"
                >
                  <option value="private">Private</option>
                  <option value="users">Named users</option>
                  <option value="tenant">Tenant ({{ entry.tenant }})</option>
                  <option
                    value="platform"
                    :disabled="!canManagePlatform && entry.sharing.audience !== 'platform'"
                  >
                    Platform
                  </option>
                </select>
              </FormField>

              <FormField
                v-slot="{ id, describedby, invalid }"
                label="Right"
                :error="sharingErrors.right?.message"
                :code="sharingErrors.right?.code"
              >
                <select
                  :id="id"
                  v-model="shareRight"
                  class="cr-select"
                  :class="{ invalid }"
                  :aria-describedby="describedby"
                  :disabled="shareAudience === 'private'"
                  data-testid="workspace-right-select"
                >
                  <option value="view">View</option>
                  <option v-if="supportsUseRight" value="use">Use</option>
                  <option v-if="shareAudience !== 'platform'" value="edit">Edit</option>
                </select>
              </FormField>

              <FormField
                v-if="shareAudience === 'users'"
                v-slot="{ id }"
                label="Named user IDs"
                required
                help="Type user ID and press Enter."
                :error="sharingErrors.users?.message"
                :code="sharingErrors.users?.code"
              >
                <div style="width: 100%" data-testid="workspace-users-field">
                  <TagInput
                    :input-id="id"
                    :model-value="shareUsers"
                    :suggestions="directorySuggestions"
                    label="Named user IDs"
                    :max="100"
                    placeholder="usr_000002"
                    @update:model-value="(next) => (shareUsers = next)"
                  />
                </div>
              </FormField>

              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :disabled="savingSharing || !sharingDirty"
                data-testid="workspace-save-sharing-btn"
                @click="handleSaveInlineSharing"
              >
                {{ savingSharing ? 'Saving…' : 'Apply sharing' }}
              </button>
            </template>

            <div v-else class="kc-side-dl">
              <div class="kc-meta-cell">
                <span class="kc-meta-label">Audience</span>
                <span class="kc-meta-value">{{ formatAudienceSummary(entry) }}</span>
              </div>
              <div class="kc-meta-cell">
                <span class="kc-meta-label">Your effective right</span>
                <span class="kc-meta-value">{{ entry.right }}</span>
              </div>
            </div>
          </section>

          <!-- Side Panel 3: Versions -->
          <section class="cr-card kc-side-card" data-testid="workspace-versions-panel">
            <h2 class="kc-side-heading">Versions ({{ versions.length }})</h2>

            <FormField
              v-if="versions.length > 0"
              v-slot="{ id, describedby }"
              label="Active version"
            >
              <select
                :id="id"
                :value="selectedVersionNumber"
                class="cr-select"
                :aria-describedby="describedby"
                data-testid="entry-version-select"
                @change="onVersionSelect"
              >
                <option v-for="v in versions" :key="v.number" :value="v.number">
                  v{{ v.number }}{{ v.number === entry.version ? ' (current)' : '' }}
                </option>
              </select>
            </FormField>

            <ul v-if="versions.length > 0" class="kc-version-list">
              <li
                v-for="ver in versions"
                :key="ver.number"
                class="kc-version-item"
                :class="{ active: ver.number === selectedVersionNumber }"
                :data-testid="`workspace-version-item-${ver.number}`"
              >
                <button
                  type="button"
                  class="kc-version-btn"
                  @click="selectVersionNumber(ver.number)"
                >
                  <span class="kc-mono" style="font-weight: 700">v{{ ver.number }}</span>
                  <span style="flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
                    {{ ver.change_note || ver.title }}
                  </span>
                  <span style="font-size: 11px; color: var(--cr-ink-muted)">{{ ver.author }}</span>
                </button>
              </li>
            </ul>

            <p v-else style="margin: 0; font-size: 13px; color: var(--cr-ink-muted)">
              Draft entry — publishing creates immutable version v1.
            </p>
          </section>
        </aside>
      </div>

      <ShareEntryModal
        :open="shareModalOpen"
        :entry="entry"
        @close="shareModalOpen = false"
        @updated="onSharingUpdated"
      />

      <LaunchEntryModal
        :open="launchModalOpen"
        :entry="entry"
        @close="launchModalOpen = false"
        @launched="onLaunched"
        @needs-approval="onNeedsApproval"
      />

      <NewVersionModal
        :open="newVersionModalOpen"
        :entry="entry"
        :known-categories="knownCategories"
        :known-tags="knownTags"
        :known-products="knownProducts"
        @close="newVersionModalOpen = false"
        @published="onNewVersionPublished"
      />
    </template>
  </div>
</template>
