import { safeExternalVideoUrl } from '../../model/markdownSafe'
import type { BlogBlockPayload, BlogBlockView, BlogContentPayload } from '../../model/types'

export const MAX_BLOG_BLOCKS = 100
export const MAX_BLOCK_TEXT_BYTES = 64 * 1024
export const MAX_BLOG_TEXT_BYTES = 256 * 1024
export const WORDS_PER_MINUTE = 200

export type BlogBlockKind = 'text' | 'video' | 'document' | 'image'
export type MarkdownToolbarAction =
  | 'heading'
  | 'bold'
  | 'italic'
  | 'list'
  | 'link'
  | 'code'
  | 'quote'

export interface EditableBlogBlock {
  id: string
  kind: BlogBlockKind
  markdown: string
  videoMode: 'upload' | 'link'
  videoAssetId: string | null
  videoUrl: string
  assetId: string | null
  title: string
  alt: string
  caption: string
}

export interface MarkdownToolbarResult {
  text: string
  selectionStart: number
  selectionEnd: number
}

const BLOCK_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/

export function utf8ByteLength(text: string): number {
  return new TextEncoder().encode(text).length
}

/**
 * Generate the next deterministic unique block ID (`blk_1`, `blk_2`, ...) matching `BlockId`.
 */
export function nextBlogBlockId(existingIds: Iterable<string>): string {
  const taken = new Set<string>(existingIds)
  let n = 1
  while (taken.has(`blk_${n}`)) {
    n += 1
  }
  return `blk_${n}`
}

export function createEditableBlogBlock(
  kind: BlogBlockKind,
  existing: readonly EditableBlogBlock[],
): EditableBlogBlock {
  const id = nextBlogBlockId(existing.map((b) => b.id))
  return {
    id,
    kind,
    markdown: '',
    videoMode: 'upload',
    videoAssetId: null,
    videoUrl: '',
    assetId: null,
    title: '',
    alt: '',
    caption: '',
  }
}

export function editableBlocksFromPayload(
  payload: BlogContentPayload | null | undefined,
): { coverAssetId: string | null; blocks: EditableBlogBlock[] } {
  if (!payload) {
    return { coverAssetId: null, blocks: [] }
  }
  const seen = new Set<string>()
  const blocks: EditableBlogBlock[] = []

  for (const raw of payload.blocks ?? []) {
    const rawId = typeof raw.id === 'string' && BLOCK_ID_PATTERN.test(raw.id) ? raw.id : null
    const id = rawId && !seen.has(rawId) ? rawId : nextBlogBlockId(seen)
    seen.add(id)

    const isLinkVideo = raw.kind === 'video' && raw.video?.kind === 'link'
    blocks.push({
      id,
      kind: raw.kind,
      markdown: raw.markdown ?? '',
      videoMode: isLinkVideo ? 'link' : 'upload',
      videoAssetId: raw.kind === 'video' && raw.video?.kind === 'asset' ? (raw.video.asset_id ?? null) : null,
      videoUrl: isLinkVideo ? (raw.video?.url ?? '') : '',
      assetId: raw.kind === 'document' || raw.kind === 'image' ? (raw.asset_id ?? null) : null,
      title: raw.title ?? '',
      alt: raw.alt ?? '',
      caption: raw.caption ?? '',
    })
  }

  return {
    coverAssetId: payload.cover_asset_id ?? null,
    blocks,
  }
}

export function isBlogBlockComplete(block: EditableBlogBlock): boolean {
  if (block.kind === 'text') return true
  if (block.kind === 'video') {
    if (block.videoMode === 'upload') return Boolean(block.videoAssetId)
    return Boolean(safeExternalVideoUrl(block.videoUrl))
  }
  return Boolean(block.assetId)
}

export function validateEditableBlogBlock(
  block: EditableBlogBlock,
): { code: string; message: string } | null {
  if (block.kind === 'text') {
    const bytes = utf8ByteLength(block.markdown)
    if (bytes > MAX_BLOCK_TEXT_BYTES) {
      return {
        code: 'block_text_too_large',
        message: `Text block exceeds the ${MAX_BLOCK_TEXT_BYTES.toLocaleString('en-US')}-byte limit.`,
      }
    }
    return null
  }
  if (block.kind === 'video') {
    if (block.videoMode === 'link') {
      const trimmed = block.videoUrl.trim()
      if (!trimmed) {
        return {
          code: 'video_required',
          message: 'Enter an external https:// video URL or switch to upload.',
        }
      }
      if (!safeExternalVideoUrl(trimmed)) {
        return {
          code: 'video_link_invalid',
          message:
            'Enter a valid http:// or https:// URL without embedded credentials or whitespace.',
        }
      }
      return null
    }
    if (!block.videoAssetId) {
      return {
        code: 'video_required',
        message: 'Upload a video file or switch to an external video link.',
      }
    }
    return null
  }
  if (block.kind === 'document') {
    if (!block.assetId) {
      return {
        code: 'document_asset_required',
        message: 'Upload a PDF, DOCX, or PPTX document for this block.',
      }
    }
    return null
  }
  if (!block.assetId) {
    return {
      code: 'image_asset_required',
      message: 'Upload a PNG, JPEG, or GIF image for this block.',
    }
  }
  return null
}

/**
 * Serialize editable state to API `BlogContentPayload`, including all complete blocks in order.
 */
export function serializeEditableBlogPayload(
  coverAssetId: string | null,
  blocks: readonly EditableBlogBlock[],
): BlogContentPayload {
  const serialized: BlogBlockPayload[] = []
  for (const b of blocks) {
    if (!isBlogBlockComplete(b)) continue
    if (b.kind === 'text') {
      serialized.push({
        id: b.id,
        kind: 'text',
        markdown: b.markdown,
      })
    } else if (b.kind === 'video') {
      if (b.videoMode === 'upload' && b.videoAssetId) {
        serialized.push({
          id: b.id,
          kind: 'video',
          video: { kind: 'asset', asset_id: b.videoAssetId, url: null },
          caption: b.caption.trim() || undefined,
        })
      } else {
        const safeUrl = safeExternalVideoUrl(b.videoUrl)
        if (safeUrl) {
          serialized.push({
            id: b.id,
            kind: 'video',
            video: { kind: 'link', url: safeUrl, asset_id: null },
            caption: b.caption.trim() || undefined,
          })
        }
      }
    } else if (b.kind === 'document' && b.assetId) {
      serialized.push({
        id: b.id,
        kind: 'document',
        asset_id: b.assetId,
        title: b.title.trim() || undefined,
      })
    } else if (b.kind === 'image' && b.assetId) {
      serialized.push({
        id: b.id,
        kind: 'image',
        asset_id: b.assetId,
        alt: b.alt.trim() || undefined,
        caption: b.caption.trim() || undefined,
      })
    }
  }
  return {
    cover_asset_id: coverAssetId ?? null,
    blocks: serialized,
  }
}

export function reorderBlogBlocks<T>(
  blocks: readonly T[],
  fromIndex: number,
  toIndex: number,
): T[] {
  const count = blocks.length
  if (
    count <= 1 ||
    !Number.isInteger(fromIndex) ||
    !Number.isInteger(toIndex) ||
    fromIndex < 0 ||
    fromIndex >= count ||
    toIndex < 0 ||
    toIndex >= count ||
    fromIndex === toIndex
  ) {
    return [...blocks]
  }
  const copy = [...blocks]
  const [moved] = copy.splice(fromIndex, 1)
  if (moved === undefined) return [...blocks]
  copy.splice(toIndex, 0, moved)
  return copy
}

export function moveBlogBlockStep<T>(
  blocks: readonly T[],
  index: number,
  direction: 'up' | 'down',
): T[] {
  const target = direction === 'up' ? index - 1 : index + 1
  return reorderBlogBlocks(blocks, index, target)
}

export function totalBlogMarkdownBytes(blocks: readonly EditableBlogBlock[]): number {
  let total = 0
  for (const b of blocks) {
    if (b.kind === 'text') {
      total += utf8ByteLength(b.markdown)
    }
  }
  return total
}

export function estimateReadingTimeMinutes(
  blocks: readonly Pick<
    BlogBlockView | BlogBlockPayload,
    'kind' | 'markdown' | 'caption' | 'title'
  >[],
  fallbackMinutes?: number | null,
): number {
  if (blocks.length === 0) {
    if (fallbackMinutes && fallbackMinutes >= 1) return Math.trunc(fallbackMinutes)
    return 1
  }
  let wordCount = 0
  let mediaBlocks = 0
  for (const b of blocks) {
    if (b.kind === 'text' && b.markdown) {
      const stripped = b.markdown
        .replace(/```[\s\S]*?```/g, ' ')
        .replace(/[#>*_`~\[\]()]/g, ' ')
      const tokens = stripped.trim().split(/\s+/).filter(Boolean)
      wordCount += tokens.length
    } else {
      mediaBlocks += 1
      const aux = `${b.title ?? ''} ${b.caption ?? ''}`.trim()
      if (aux) {
        wordCount += aux.split(/\s+/).filter(Boolean).length
      }
    }
  }
  const textMinutes = wordCount > 0 ? wordCount / WORDS_PER_MINUTE : 0
  const mediaMinutes = mediaBlocks * 0.5
  return Math.max(1, Math.ceil(textMinutes + mediaMinutes))
}

/**
 * Pure Markdown toolbar formatter for heading, bold, italic, list, link, code, and quote (T84 c2).
 */
export function applyMarkdownToolbarAction(
  source: string,
  rawStart: number,
  rawEnd: number,
  action: MarkdownToolbarAction,
): MarkdownToolbarResult {
  const len = source.length
  const start = Math.max(0, Math.min(len, Math.trunc(rawStart) || 0))
  const end = Math.max(start, Math.min(len, Math.trunc(rawEnd) || 0))
  const before = source.slice(0, start)
  const selected = source.slice(start, end)
  const after = source.slice(end)
  const needsLeadingNewline = before.length > 0 && !before.endsWith('\n')

  if (action === 'bold') {
    const inner = selected || 'bold text'
    const next = `${before}**${inner}**${after}`
    return {
      text: next,
      selectionStart: start + 2,
      selectionEnd: start + 2 + inner.length,
    }
  }

  if (action === 'italic') {
    const inner = selected || 'italic text'
    const next = `${before}*${inner}*${after}`
    return {
      text: next,
      selectionStart: start + 1,
      selectionEnd: start + 1 + inner.length,
    }
  }

  if (action === 'link') {
    const label = selected || 'link text'
    const defaultUrl = 'https://example.invalid'
    const snippet = `[${label}](${defaultUrl})`
    const next = `${before}${snippet}${after}`
    const urlStart = start + label.length + 3
    return {
      text: next,
      selectionStart: urlStart,
      selectionEnd: urlStart + defaultUrl.length,
    }
  }

  if (action === 'code') {
    if (selected.includes('\n')) {
      const prefix = needsLeadingNewline ? '\n```\n' : '```\n'
      const suffix = after.length > 0 && !after.startsWith('\n') ? '\n```\n' : '\n```'
      const next = `${before}${prefix}${selected}${suffix}${after}`
      return {
        text: next,
        selectionStart: start + prefix.length,
        selectionEnd: start + prefix.length + selected.length,
      }
    }
    const inner = selected || 'code'
    const next = `${before}\`${inner}\`${after}`
    return {
      text: next,
      selectionStart: start + 1,
      selectionEnd: start + 1 + inner.length,
    }
  }

  if (action === 'heading') {
    const inner = selected || 'Section heading'
    const prefix = needsLeadingNewline ? '\n## ' : '## '
    const next = `${before}${prefix}${inner}${after}`
    return {
      text: next,
      selectionStart: start + prefix.length,
      selectionEnd: start + prefix.length + inner.length,
    }
  }

  if (action === 'list') {
    const lines = (selected || 'List item').split('\n')
    const formatted = lines.map((line) => (line.startsWith('- ') ? line : `- ${line}`)).join('\n')
    const prefix = needsLeadingNewline ? '\n' : ''
    const next = `${before}${prefix}${formatted}${after}`
    return {
      text: next,
      selectionStart: start + prefix.length,
      selectionEnd: start + prefix.length + formatted.length,
    }
  }

  // action === 'quote'
  const lines = (selected || 'Quoted note').split('\n')
  const formatted = lines.map((line) => (line.startsWith('> ') ? line : `> ${line}`)).join('\n')
  const prefix = needsLeadingNewline ? '\n' : ''
  const next = `${before}${prefix}${formatted}${after}`
  return {
    text: next,
    selectionStart: start + prefix.length,
    selectionEnd: start + prefix.length + formatted.length,
  }
}
