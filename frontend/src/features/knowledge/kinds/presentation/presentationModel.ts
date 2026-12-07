import type { KindDraftContentPayload } from '../registry'
import type {
  AssetView,
  EntrySummary,
  EntryView,
  PresentationContentPayload,
  PresentationContentView,
  PresentationOutlinePayload,
  PresentationOutlineView,
  PresentationSlideView,
  VersionView,
} from '../../model/types'
import {
  type FileLikeMetadata,
  type KnowledgeUploadLimits,
  PPTX_MEDIA_TYPE,
  formatBytes,
  inferDeclaredMediaType,
  resolveKnowledgeLimits,
} from '../../model/uploadValidation'

export type PresentationUploadRole = 'deck' | 'pdf'

export const PDF_MEDIA_TYPE = 'application/pdf'

/**
 * Narrowed API view types reflecting T82 backend fields (`AssetView.outline` and
 * `EntrySummary.slide_count`) without modifying shared `model/types.ts`.
 */
export interface PresentationAssetView extends AssetView {
  outline?: PresentationOutlineView | null
}

export interface PresentationEntrySummary extends EntrySummary {
  slide_count?: number | null
}

export type PresentationPrecheckResult =
  | {
      ok: true
      declaredType: string
      maxBytes: number
    }
  | {
      ok: false
      code: 'upload_empty' | 'upload_too_large' | 'type_not_allowed'
      message: string
      maxBytes: number
    }

export const EMPTY_PRESENTATION_OUTLINE: PresentationOutlineView = {
  slide_count: 0,
  slides: [],
  thumbnail_asset_id: null,
}

export function normalizePresentationOutline(
  raw?: PresentationOutlineView | PresentationOutlinePayload | null,
): PresentationOutlineView {
  if (!raw) {
    return {
      slide_count: 0,
      slides: [],
      thumbnail_asset_id: null,
    }
  }
  const slides: PresentationSlideView[] = Array.isArray(raw.slides)
    ? raw.slides
        .map((s, idx) => ({
          number: typeof s.number === 'number' && Number.isFinite(s.number) ? s.number : idx + 1,
          title: typeof s.title === 'string' ? s.title : '',
          notes: typeof s.notes === 'string' ? s.notes : '',
        }))
        .sort((a, b) => a.number - b.number)
    : []
  const slideCount =
    typeof raw.slide_count === 'number' && Number.isFinite(raw.slide_count) && raw.slide_count >= 0
      ? raw.slide_count
      : slides.length
  return {
    slide_count: slideCount,
    slides,
    thumbnail_asset_id: raw.thumbnail_asset_id ?? null,
  }
}

export function normalizePresentationContent(
  raw?: PresentationContentView | PresentationContentPayload | null,
): PresentationContentView {
  if (!raw) {
    return {
      deck_asset_id: null,
      pdf_asset_id: null,
      outline: normalizePresentationOutline(null),
    }
  }
  const deckAssetId = raw.deck_asset_id ?? null
  return {
    deck_asset_id: deckAssetId,
    pdf_asset_id: raw.pdf_asset_id ?? null,
    outline: deckAssetId ? normalizePresentationOutline(raw.outline) : normalizePresentationOutline(null),
  }
}

export function serializePresentationDraftPayload(
  deckAssetId: string | null,
  pdfAssetId: string | null,
  outline?: PresentationOutlineView | PresentationOutlinePayload | null,
): PresentationContentPayload {
  if (!deckAssetId) {
    return {
      deck_asset_id: null,
      pdf_asset_id: pdfAssetId ?? null,
      outline: {
        slide_count: 0,
        slides: [],
        thumbnail_asset_id: null,
      },
    }
  }
  const normalized = normalizePresentationOutline(outline)
  return {
    deck_asset_id: deckAssetId,
    pdf_asset_id: pdfAssetId ?? null,
    outline: {
      slide_count: normalized.slide_count,
      slides: normalized.slides.map((s) => ({
        number: s.number,
        title: s.title,
        notes: s.notes,
      })),
      thumbnail_asset_id: normalized.thumbnail_asset_id,
    },
  }
}

export function extractIncomingPresentationPayload(
  draftContent: KindDraftContentPayload,
  entry: EntryView,
): PresentationContentView {
  if (
    draftContent &&
    typeof draftContent === 'object' &&
    ('deck_asset_id' in draftContent || 'pdf_asset_id' in draftContent || 'outline' in draftContent)
  ) {
    return normalizePresentationContent(draftContent as PresentationContentPayload)
  }
  return normalizePresentationContent(entry.draft?.presentation ?? entry.presentation)
}

export function resolveActivePresentationContent(opts: {
  isEditPreview: boolean
  draftContent?: KindDraftContentPayload
  selectedVersion?: VersionView | null
  entry: EntryView
}): PresentationContentView {
  if (opts.isEditPreview) {
    return extractIncomingPresentationPayload(opts.draftContent ?? null, opts.entry)
  }
  if (opts.selectedVersion?.presentation) {
    return normalizePresentationContent(opts.selectedVersion.presentation)
  }
  return normalizePresentationContent(
    opts.entry.presentation ?? opts.entry.draft?.presentation ?? null,
  )
}

/**
 * Filter presentation slides in real time by slide title, speaker notes, or slide number (T85 c4).
 */
export function filterPresentationSlides(
  slides: readonly PresentationSlideView[],
  rawQuery: string,
): PresentationSlideView[] {
  const trimmed = rawQuery.trim().toLowerCase()
  if (!trimmed) return [...slides]
  const tokens = trimmed.split(/\s+/).filter(Boolean)
  return slides.filter((slide) => {
    const haystack = `slide ${slide.number} #${slide.number} ${slide.title} ${slide.notes}`.toLowerCase()
    return tokens.every((tok) => haystack.includes(tok))
  })
}

export function formatSlideCountLabel(count: number | null | undefined): string {
  const safe = typeof count === 'number' && Number.isFinite(count) && count >= 0 ? Math.trunc(count) : 0
  return `${safe} ${safe === 1 ? 'slide' : 'slides'}`
}

/**
 * Client-side pre-upload check for Presentation deck (`.pptx`) and PDF rendition (`.pdf`)
 * BEFORE sending a single byte over the network (T85 c1–c3, Amendment A4.7, Invariant 14).
 */
export function validatePresentationAssetPrecheck(
  file: FileLikeMetadata,
  role: PresentationUploadRole,
  limits?: Partial<KnowledgeUploadLimits>,
): PresentationPrecheckResult {
  const resolved = resolveKnowledgeLimits(limits)
  const maxBytes = role === 'deck' ? resolved.maxPresentationBytes : resolved.maxDocumentBytes
  const roleLabel = role === 'deck' ? 'presentation deck' : 'PDF rendition'
  const declaredType = inferDeclaredMediaType(file?.name ?? '', file?.type ?? '', 'document')

  if (!file || file.size < 1) {
    return {
      ok: false,
      code: 'upload_empty',
      message: `Selected ${roleLabel} file is empty (0 B). Choose a non-empty file.`,
      maxBytes,
    }
  }

  if (file.size > maxBytes) {
    return {
      ok: false,
      code: 'upload_too_large',
      message: `Selected ${roleLabel} (${formatBytes(file.size)}) exceeds the maximum limit of ${formatBytes(maxBytes)} (${maxBytes.toLocaleString('en-US')} bytes). Nothing was sent.`,
      maxBytes,
    }
  }

  if (role === 'deck' && declaredType !== PPTX_MEDIA_TYPE) {
    return {
      ok: false,
      code: 'type_not_allowed',
      message: `File type "${declaredType}" is not allowed for a presentation deck. Upload a PowerPoint (.pptx) file.`,
      maxBytes,
    }
  }

  if (role === 'pdf' && declaredType !== PDF_MEDIA_TYPE) {
    return {
      ok: false,
      code: 'type_not_allowed',
      message: `File type "${declaredType}" is not allowed for a PDF rendition. Upload a PDF (.pdf) file.`,
      maxBytes,
    }
  }

  return {
    ok: true,
    declaredType,
    maxBytes,
  }
}
