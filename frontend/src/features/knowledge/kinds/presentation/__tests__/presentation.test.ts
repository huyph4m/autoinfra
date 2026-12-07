import { renderToString } from 'vue/server-renderer'
import { createSSRApp, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import type { EntryView, VersionView } from '../../../model/types'
import {
  DEFAULT_MAX_DOCUMENT_BYTES,
  DEFAULT_MAX_PRESENTATION_BYTES,
  PPTX_MEDIA_TYPE,
} from '../../../model/uploadValidation'
import { discoverKnowledgeKinds, getKnowledgeKindModule } from '../../registry'
import PresentationKindCard from '../PresentationKindCard.vue'
import PresentationOutlinePanel from '../PresentationOutlinePanel.vue'
import {
  PDF_MEDIA_TYPE,
  type PresentationEntrySummary,
  filterPresentationSlides,
  formatSlideCountLabel,
  normalizePresentationContent,
  normalizePresentationOutline,
  resolveActivePresentationContent,
  serializePresentationDraftPayload,
  validatePresentationAssetPrecheck,
} from '../presentationModel'
import presentationKind from '../register'

function makeSampleEntry(overrides: Partial<EntryView> = {}): EntryView {
  return {
    id: 'lib_000101',
    kind: 'presentation',
    tenant: 'acme',
    owner: 'usr_000001',
    status: 'published',
    sharing: { audience: 'tenant', right: 'view', users: [] },
    right: 'edit',
    manage: true,
    version: 2,
    revision: 4,
    revision_digest: 'sha256:aaaa',
    source_scenario_id: null,
    source_revision_id: null,
    topology: null,
    video: null,
    script_version: null,
    assets: [],
    title: 'NGFW POC Architecture Deck',
    summary: 'Zero Trust East-West micro-segmentation briefing.',
    category: 'architecture',
    tags: ['ngfw', 'zero-trust'],
    products: ['acme-ngfw'],
    difficulty: 'intermediate',
    estimated_duration_minutes: null,
    estimated_resources: { vcpu: 0, memory_mb: 0, storage_gb: 0 },
    author: 'usr_000001',
    change_note: 'v2 deck',
    published_at: '2026-12-07T10:00:00Z',
    has_video: false,
    created_at: '2026-12-07T09:00:00Z',
    updated_at: '2026-12-07T10:00:00Z',
    presentation: {
      deck_asset_id: 'ast_v2_deck',
      pdf_asset_id: 'ast_v2_pdf',
      outline: {
        slide_count: 3,
        slides: [
          { number: 1, title: 'Zero Trust Segmentation v2', notes: 'Updated micro-perimeter rules.' },
          { number: 2, title: 'Packet Capture Triage v2', notes: 'Inspect Suricata flow correlation.' },
          { number: 3, title: 'Containment Automation', notes: 'Trigger WireGuard quarantine.' },
        ],
        thumbnail_asset_id: 'ast_v2_thumb',
      },
    },
    draft: null,
    ...overrides,
  }
}

describe('T85 Presentation kind registration, pre-upload limits, outline search & version resolution', () => {
  it('auto-discovers kinds/presentation/register.ts with draft support and view/edit rights', () => {
    expect(presentationKind.kind).toBe('presentation')
    expect(presentationKind.label).toBe('Presentation')
    expect(presentationKind.pluralLabel).toBe('Presentations')
    expect(presentationKind.badgeLabel).toBe('PRESENTATION')
    expect(presentationKind.icon).toBe('presentation')
    expect(presentationKind.order).toBe(30)
    expect(presentationKind.createMode).toBe('draft')
    expect(presentationKind.supportsDraft).toBe(true)
    expect(presentationKind.supportedRights).toEqual(['view', 'edit'])

    const discovered = getKnowledgeKindModule('presentation', discoverKnowledgeKinds())
    expect(discovered.isFallback).toBeUndefined()
    expect(discovered.card).toBe(presentationKind.card)
    expect(discovered.reader).toBe(presentationKind.reader)
    expect(discovered.editor).toBe(presentationKind.editor)
  })

  it('pre-checks .pptx deck and .pdf rendition size limits & media types before sending any byte (T85 c1–c3)', () => {
    // Valid .pptx deck (by MIME and by extension fallback)
    expect(
      validatePresentationAssetPrecheck(
        { name: 'ngfw-poc.pptx', size: 2 * 1024 * 1024, type: PPTX_MEDIA_TYPE },
        'deck',
      ),
    ).toEqual({
      ok: true,
      declaredType: PPTX_MEDIA_TYPE,
      maxBytes: DEFAULT_MAX_PRESENTATION_BYTES,
    })

    expect(
      validatePresentationAssetPrecheck(
        { name: 'ngfw-poc.pptx', size: 4096, type: '' },
        'deck',
      ),
    ).toEqual({
      ok: true,
      declaredType: PPTX_MEDIA_TYPE,
      maxBytes: DEFAULT_MAX_PRESENTATION_BYTES,
    })

    // Empty deck rejected
    const emptyDeck = validatePresentationAssetPrecheck(
      { name: 'empty.pptx', size: 0, type: PPTX_MEDIA_TYPE },
      'deck',
    )
    expect(emptyDeck.ok).toBe(false)
    if (!emptyDeck.ok) {
      expect(emptyDeck.code).toBe('upload_empty')
    }

    // Over knowledge_max_presentation_bytes limit rejected before sending any byte
    const overDeck = validatePresentationAssetPrecheck(
      { name: 'huge.pptx', size: 4096, type: PPTX_MEDIA_TYPE },
      'deck',
      { maxPresentationBytes: 2048 },
    )
    expect(overDeck.ok).toBe(false)
    if (!overDeck.ok) {
      expect(overDeck.code).toBe('upload_too_large')
      expect(overDeck.maxBytes).toBe(2048)
      expect(overDeck.message).toContain('2.0 KB')
      expect(overDeck.message).toContain('Nothing was sent')
    }

    // Non-PPTX (e.g. PDF or HTML) rejected for deck slot
    const wrongTypeForDeck = validatePresentationAssetPrecheck(
      { name: 'handout.pdf', size: 1024, type: PDF_MEDIA_TYPE },
      'deck',
    )
    expect(wrongTypeForDeck.ok).toBe(false)
    if (!wrongTypeForDeck.ok) {
      expect(wrongTypeForDeck.code).toBe('type_not_allowed')
    }

    // Valid PDF rendition & wrong type / oversize rejection for PDF slot
    expect(
      validatePresentationAssetPrecheck(
        { name: 'ngfw-poc.pdf', size: 512 * 1024, type: PDF_MEDIA_TYPE },
        'pdf',
      ),
    ).toEqual({
      ok: true,
      declaredType: PDF_MEDIA_TYPE,
      maxBytes: DEFAULT_MAX_DOCUMENT_BYTES,
    })

    const pptxInPdfSlot = validatePresentationAssetPrecheck(
      { name: 'deck.pptx', size: 1024, type: PPTX_MEDIA_TYPE },
      'pdf',
    )
    expect(pptxInPdfSlot.ok).toBe(false)
    if (!pptxInPdfSlot.ok) {
      expect(pptxInPdfSlot.code).toBe('type_not_allowed')
    }
  })

  it('normalizes outlines, filters slides by title, notes, or slide number, and resolves historical versions (T85 c3, c4)', () => {
    const rawOutline = normalizePresentationOutline({
      slide_count: 3,
      slides: [
        { number: 2, title: 'Packet Capture Triage', notes: 'Inspect Zeek & Suricata flow logs.' },
        { number: 1, title: 'Zero Trust Segmentation', notes: 'Verify micro-perimeter East-West controls.' },
        { number: 3, title: 'Containment Automation', notes: '' },
      ],
      thumbnail_asset_id: 'ast_thumb_1',
    })
    expect(rawOutline.slides.map((s) => s.number)).toEqual([1, 2, 3])
    expect(formatSlideCountLabel(1)).toBe('1 slide')
    expect(formatSlideCountLabel(24)).toBe('24 slides')
    expect(formatSlideCountLabel(null)).toBe('0 slides')

    // Search by title, by speaker notes, by slide number, and unmatched query
    expect(filterPresentationSlides(rawOutline.slides, 'triage').map((s) => s.number)).toEqual([2])
    expect(filterPresentationSlides(rawOutline.slides, 'suricata flow').map((s) => s.number)).toEqual([2])
    expect(filterPresentationSlides(rawOutline.slides, 'slide 3').map((s) => s.number)).toEqual([3])
    expect(filterPresentationSlides(rawOutline.slides, '   ').map((s) => s.number)).toEqual([1, 2, 3])
    expect(filterPresentationSlides(rawOutline.slides, 'nonexistent-keyword')).toEqual([])

    // Draft payload serialization clears outline cleanly when deck_asset_id is null
    expect(serializePresentationDraftPayload(null, 'ast_pdf', rawOutline)).toEqual({
      deck_asset_id: null,
      pdf_asset_id: 'ast_pdf',
      outline: { slide_count: 0, slides: [], thumbnail_asset_id: null },
    })
    expect(normalizePresentationContent({ deck_asset_id: null, pdf_asset_id: null, outline: rawOutline }).outline.slide_count).toBe(0)

    // Historical version v1 vs active v2 vs live Preview resolution
    const entry = makeSampleEntry()
    const v1: VersionView = {
      number: 1,
      kind: 'presentation',
      title: 'NGFW POC Architecture Deck',
      summary: 'v1',
      category: 'architecture',
      tags: ['ngfw'],
      products: ['acme-ngfw'],
      difficulty: 'intermediate',
      change_note: 'v1 initial deck',
      author: 'usr_000001',
      published_at: '2026-12-07T09:00:00Z',
      revision_digest: 'sha256:1111',
      presentation: {
        deck_asset_id: 'ast_v1_deck',
        pdf_asset_id: 'ast_v1_pdf',
        outline: {
          slide_count: 2,
          slides: [
            { number: 1, title: 'Zero Trust Segmentation', notes: 'v1 notes' },
            { number: 2, title: 'Packet Capture Triage', notes: 'v1 flow notes' },
          ],
          thumbnail_asset_id: 'ast_v1_thumb',
        },
      },
    }

    const resolvedV1 = resolveActivePresentationContent({
      isEditPreview: false,
      selectedVersion: v1,
      entry,
    })
    expect(resolvedV1.deck_asset_id).toBe('ast_v1_deck')
    expect(resolvedV1.outline.slide_count).toBe(2)

    const resolvedCurrent = resolveActivePresentationContent({
      isEditPreview: false,
      selectedVersion: null,
      entry,
    })
    expect(resolvedCurrent.deck_asset_id).toBe('ast_v2_deck')
    expect(resolvedCurrent.outline.slide_count).toBe(3)

    const resolvedPreview = resolveActivePresentationContent({
      isEditPreview: true,
      draftContent: {
        deck_asset_id: 'ast_staged_v3',
        pdf_asset_id: null,
        outline: {
          slide_count: 1,
          slides: [{ number: 1, title: 'Staged Preview Slide', notes: 'Preview note' }],
          thumbnail_asset_id: null,
        },
      },
      selectedVersion: v1,
      entry,
    })
    expect(resolvedPreview.deck_asset_id).toBe('ast_staged_v3')
    expect(resolvedPreview.outline.slides[0]?.title).toBe('Staged Preview Slide')
  })

  it('renders PresentationKindCard and PresentationOutlinePanel cleanly without inline embeds or unsafe markup', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/knowledge', component: { render: () => h('div') } },
        { path: '/knowledge/:id', component: { render: () => h('div') } },
      ],
    })
    await router.push('/knowledge')
    await router.isReady()

    const summary: PresentationEntrySummary = {
      ...makeSampleEntry(),
      slide_count: 24,
    }

    const cardApp = createSSRApp({
      render: () => h(PresentationKindCard, { entry: summary }),
    })
    cardApp.use(router)
    const cardHtml = await renderToString(cardApp)
    expect(cardHtml).toContain('PRESENTATION')
    expect(cardHtml).toContain('24 slides')
    expect(cardHtml).toContain('acme-ngfw')
    expect(cardHtml).toContain('Open')

    const outlineApp = createSSRApp({
      render: () =>
        h(PresentationOutlinePanel, {
          entryId: 'lib_000101',
          entryTitle: 'NGFW POC Architecture Deck',
          outline: {
            slide_count: 2,
            slides: [
              {
                number: 1,
                title: 'Slide One <script>evil()</script>',
                notes: 'Speaker notes for slide 1.',
              },
              {
                number: 2,
                title: 'Slide Two',
                notes: '',
              },
            ],
            thumbnail_asset_id: null,
          },
        }),
    })
    const outlineHtml = await renderToString(outlineApp)
    expect(outlineHtml).toContain('2 slides')
    expect(outlineHtml).toContain('Slide One &lt;script&gt;evil()&lt;/script&gt;')
    expect(outlineHtml).not.toContain('<script>evil()</script>')
    expect(outlineHtml).toContain('Show speaker notes')
    expect(outlineHtml).toContain('No speaker notes')
    expect(outlineHtml).not.toContain('<iframe')
    expect(outlineHtml).not.toContain('<object')
    expect(outlineHtml).not.toContain('<embed')
  })
})
