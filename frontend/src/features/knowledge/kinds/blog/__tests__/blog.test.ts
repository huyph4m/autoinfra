import { renderToString } from 'vue/server-renderer'
import { createSSRApp, h } from 'vue'
import { describe, expect, it } from 'vitest'
import SafeHtmlProse from '../../../components/SafeHtmlProse'
import { discoverKnowledgeKinds, getKnowledgeKindModule } from '../../registry'
import { renderSafeMarkdown } from '../../../model/markdownSafe'
import blogKind from '../register'
import {
  MAX_BLOCK_TEXT_BYTES,
  applyMarkdownToolbarAction,
  createEditableBlogBlock,
  editableBlocksFromPayload,
  estimateReadingTimeMinutes,
  isBlogBlockComplete,
  moveBlogBlockStep,
  nextBlogBlockId,
  reorderBlogBlocks,
  serializeEditableBlogPayload,
  totalBlogMarkdownBytes,
  validateEditableBlogBlock,
} from '../blogModel'

describe('T84 Blog kind registration, block editor model, Markdown toolbar & XSS safety', () => {
  it('auto-discovers kinds/blog/register.ts with draft support and view/edit rights', () => {
    expect(blogKind.kind).toBe('blog')
    expect(blogKind.badgeLabel).toBe('BLOG')
    expect(blogKind.createMode).toBe('draft')
    expect(blogKind.supportsDraft).toBe(true)
    expect(blogKind.supportedRights).toEqual(['view', 'edit'])

    const discovered = getKnowledgeKindModule('blog', discoverKnowledgeKinds())
    expect(discovered.isFallback).toBeUndefined()
    expect(discovered.card).toBe(blogKind.card)
    expect(discovered.reader).toBe(blogKind.reader)
    expect(discovered.editor).toBe(blogKind.editor)
  })

  it('creates, validates, reorders (pointer & keyboard), and round-trips all four blog block kinds', () => {
    expect(nextBlogBlockId(['blk_1', 'blk_2'])).toBe('blk_3')

    const textBlock = createEditableBlogBlock('text', [])
    textBlock.markdown = '## Detection Notes\n\nInspect firewall thresholds.'
    const uploadVideoBlock = createEditableBlogBlock('video', [textBlock])
    uploadVideoBlock.videoMode = 'upload'
    uploadVideoBlock.videoAssetId = 'ast_000010'
    uploadVideoBlock.caption = 'Recorded walkthrough'

    const linkVideoBlock = createEditableBlogBlock('video', [textBlock, uploadVideoBlock])
    linkVideoBlock.videoMode = 'link'
    linkVideoBlock.videoUrl = 'https://videos.example.org/ips-demo'

    const docBlock = createEditableBlogBlock('document', [
      textBlock,
      uploadVideoBlock,
      linkVideoBlock,
    ])
    docBlock.assetId = 'ast_000011'
    docBlock.title = 'IPS Tuning Guide'

    const imgBlock = createEditableBlogBlock('image', [
      textBlock,
      uploadVideoBlock,
      linkVideoBlock,
      docBlock,
    ])
    imgBlock.assetId = 'ast_000012'
    imgBlock.alt = 'Network segmentation diagram'
    imgBlock.caption = 'Figure 1'

    const initialOrder = [textBlock, uploadVideoBlock, linkVideoBlock, docBlock, imgBlock]
    expect(initialOrder.every((b) => isBlogBlockComplete(b))).toBe(true)

    // Keyboard step reorder (up / down)
    const afterDown = moveBlogBlockStep(initialOrder, 0, 'down')
    expect(afterDown.map((b) => b.id)).toEqual([
      uploadVideoBlock.id,
      textBlock.id,
      linkVideoBlock.id,
      docBlock.id,
      imgBlock.id,
    ])
    const afterUp = moveBlogBlockStep(afterDown, 1, 'up')
    expect(afterUp.map((b) => b.id)).toEqual(initialOrder.map((b) => b.id))

    // Pointer drag reorder (move document block from index 3 to index 1)
    const afterDrag = reorderBlogBlocks(initialOrder, 3, 1)
    expect(afterDrag.map((b) => b.id)).toEqual([
      textBlock.id,
      docBlock.id,
      uploadVideoBlock.id,
      linkVideoBlock.id,
      imgBlock.id,
    ])

    // Out-of-bounds reorder is a safe no-op
    expect(reorderBlogBlocks(initialOrder, -1, 2).map((b) => b.id)).toEqual(
      initialOrder.map((b) => b.id),
    )

    const payload = serializeEditableBlogPayload('ast_000099', afterDrag)
    expect(payload).toEqual({
      cover_asset_id: 'ast_000099',
      blocks: [
        { id: textBlock.id, kind: 'text', markdown: textBlock.markdown },
        { id: docBlock.id, kind: 'document', asset_id: 'ast_000011', title: 'IPS Tuning Guide' },
        {
          id: uploadVideoBlock.id,
          kind: 'video',
          video: { kind: 'asset', asset_id: 'ast_000010', url: null },
          caption: 'Recorded walkthrough',
        },
        {
          id: linkVideoBlock.id,
          kind: 'video',
          video: { kind: 'link', url: 'https://videos.example.org/ips-demo', asset_id: null },
          caption: undefined,
        },
        {
          id: imgBlock.id,
          kind: 'image',
          asset_id: 'ast_000012',
          alt: 'Network segmentation diagram',
          caption: 'Figure 1',
        },
      ],
    })

    // Round-trip back into editable blocks
    const rehydrated = editableBlocksFromPayload(payload)
    expect(rehydrated.coverAssetId).toBe('ast_000099')
    expect(rehydrated.blocks.map((b) => b.id)).toEqual(afterDrag.map((b) => b.id))
    expect(rehydrated.blocks[3]?.videoMode).toBe('link')
    expect(rehydrated.blocks[3]?.videoUrl).toBe('https://videos.example.org/ips-demo')
  })

  it('rejects incomplete media blocks, credential/unsafe video links, and oversize text blocks', () => {
    const emptyDoc = createEditableBlogBlock('document', [])
    expect(isBlogBlockComplete(emptyDoc)).toBe(false)
    expect(validateEditableBlogBlock(emptyDoc)?.code).toBe('document_asset_required')
    expect(serializeEditableBlogPayload(null, [emptyDoc]).blocks).toEqual([])

    const badLinkVideo = createEditableBlogBlock('video', [])
    badLinkVideo.videoMode = 'link'
    badLinkVideo.videoUrl = 'javascript:alert(1)'
    expect(isBlogBlockComplete(badLinkVideo)).toBe(false)
    expect(validateEditableBlogBlock(badLinkVideo)?.code).toBe('video_link_invalid')

    const hugeText = createEditableBlogBlock('text', [])
    hugeText.markdown = 'a'.repeat(MAX_BLOCK_TEXT_BYTES + 10)
    expect(validateEditableBlogBlock(hugeText)?.code).toBe('block_text_too_large')
    expect(totalBlogMarkdownBytes([hugeText])).toBe(MAX_BLOCK_TEXT_BYTES + 10)
  })

  it('applies all 7 Markdown toolbar actions (heading, bold, italic, list, link, code, quote) and neutralizes hostile Markdown in SafeHtmlProse (T84 c2)', async () => {
    const hRes = applyMarkdownToolbarAction('Intro', 5, 5, 'heading')
    expect(hRes.text).toBe('Intro\n## Section heading')

    const bRes = applyMarkdownToolbarAction('Tune threshold now', 5, 14, 'bold')
    expect(bRes.text).toBe('Tune **threshold** now')

    const iRes = applyMarkdownToolbarAction('Tune threshold now', 5, 14, 'italic')
    expect(iRes.text).toBe('Tune *threshold* now')

    const listRes = applyMarkdownToolbarAction('First\nSecond', 0, 12, 'list')
    expect(listRes.text).toBe('- First\n- Second')

    const linkRes = applyMarkdownToolbarAction('Read guide', 5, 10, 'link')
    expect(linkRes.text).toBe('Read [guide](https://example.invalid)')

    const inlineCode = applyMarkdownToolbarAction('Run status check', 4, 10, 'code')
    expect(inlineCode.text).toBe('Run `status` check')

    const blockCode = applyMarkdownToolbarAction('line1\nline2', 0, 11, 'code')
    expect(blockCode.text).toBe('```\nline1\nline2\n```')

    const quoteRes = applyMarkdownToolbarAction('Important caveat', 0, 16, 'quote')
    expect(quoteRes.text).toBe('> Important caveat')

    // Hostile Markdown test via renderSafeMarkdown -> SafeHtmlProse VNodes
    const hostile = [
      '## Threat Hunting',
      '<script>window.__xss = 1</script>',
      '[Click me](javascript:alert(document.cookie))',
      '<img src="x" onerror="window.__xss=2">',
      '> Safe **bold** and `code`',
    ].join('\n\n')

    const safeHtml = renderSafeMarkdown(hostile)
    const app = createSSRApp({
      render: () => h(SafeHtmlProse, { html: safeHtml }),
    })
    const renderedMarkup = await renderToString(app)
    expect(renderedMarkup).toContain('<h2>Threat Hunting</h2>')
    expect(renderedMarkup).toContain('<strong>bold</strong>')
    expect(renderedMarkup).toContain('<code>code</code>')
    expect(renderedMarkup).not.toContain('<script')
    expect(renderedMarkup).not.toContain('href="javascript')
    expect(renderedMarkup).not.toContain('<img')
  })

  it('computes deterministic article reading time estimates', () => {
    expect(estimateReadingTimeMinutes([], 6)).toBe(6)
    expect(estimateReadingTimeMinutes([{ kind: 'text', markdown: 'short note' }])).toBe(1)
    const fiveHundredWords = Array.from({ length: 500 }, (_v, i) => `word${i}`).join(' ')
    expect(estimateReadingTimeMinutes([{ kind: 'text', markdown: fiveHundredWords }])).toBe(3)
  })
})
