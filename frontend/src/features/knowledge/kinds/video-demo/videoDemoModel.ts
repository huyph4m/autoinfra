import type {
  VideoChapterPayload,
  VideoChapterView,
  VideoDemoContentPayload,
} from '../../model/types'
import { safeExternalVideoUrl } from '../../model/markdownSafe'

export const MAX_VIDEO_CHAPTERS = 200
export const MAX_CHAPTER_SECONDS = 864_000
export const MAX_DESCRIPTION_BYTES = 256 * 1024

export type VideoMdToolbarAction =
  | 'heading'
  | 'bold'
  | 'italic'
  | 'list'
  | 'link'
  | 'code'
  | 'quote'

export function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length
}

/**
 * Format integer seconds as `M:SS` or `H:MM:SS` (`0` -> `0:00`, `75` -> `1:15`, `3661` -> `1:01:01`).
 */
export function formatChapterTimestamp(totalSeconds: number): string {
  const clamped = Math.max(0, Math.trunc(Number(totalSeconds) || 0))
  const hours = Math.floor(clamped / 3600)
  const minutes = Math.floor((clamped % 3600) / 60)
  const seconds = clamped % 60
  const secStr = String(seconds).padStart(2, '0')
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${secStr}`
  }
  return `${minutes}:${secStr}`
}

export type TimestampParseResult =
  | { ok: true; seconds: number }
  | {
      ok: false
      code: 'timestamp_invalid' | 'timestamp_out_of_range'
      message: string
    }

/**
 * Parse a chapter timestamp in integer seconds (`"0"`, `"45"`, `"125"`), `MM:SS` (`"1:15"`),
 * or `HH:MM:SS` (`"01:02:03"`).
 */
export function parseChapterTimestamp(raw: string | number): TimestampParseResult {
  if (typeof raw === 'number') {
    if (!Number.isInteger(raw) || raw < 0) {
      return {
        ok: false,
        code: 'timestamp_invalid',
        message: 'Timestamp must be a non-negative whole second or MM:SS value.',
      }
    }
    if (raw > MAX_CHAPTER_SECONDS) {
      return {
        ok: false,
        code: 'timestamp_out_of_range',
        message: `Timestamp cannot exceed ${formatChapterTimestamp(MAX_CHAPTER_SECONDS)} (${MAX_CHAPTER_SECONDS}s).`,
      }
    }
    return { ok: true, seconds: raw }
  }

  const trimmed = String(raw ?? '').trim()
  if (!trimmed) {
    return {
      ok: false,
      code: 'timestamp_invalid',
      message: 'Enter a chapter timestamp (e.g. 0:00, 1:30, or integer seconds).',
    }
  }

  let totalSeconds: number
  if (/^\d+$/.test(trimmed)) {
    totalSeconds = Number.parseInt(trimmed, 10)
  } else {
    const parts = trimmed.split(':')
    if ((parts.length !== 2 && parts.length !== 3) || parts.some((p) => !/^\d+$/.test(p))) {
      return {
        ok: false,
        code: 'timestamp_invalid',
        message: 'Use MM:SS, HH:MM:SS, or non-negative integer seconds.',
      }
    }
    if (parts.length === 2) {
      const mins = Number.parseInt(parts[0]!, 10)
      const secs = Number.parseInt(parts[1]!, 10)
      if (secs >= 60) {
        return {
          ok: false,
          code: 'timestamp_invalid',
          message: 'Seconds in MM:SS must be between 00 and 59.',
        }
      }
      totalSeconds = mins * 60 + secs
    } else {
      const hrs = Number.parseInt(parts[0]!, 10)
      const mins = Number.parseInt(parts[1]!, 10)
      const secs = Number.parseInt(parts[2]!, 10)
      if (mins >= 60 || secs >= 60) {
        return {
          ok: false,
          code: 'timestamp_invalid',
          message: 'Minutes and seconds in HH:MM:SS must be between 00 and 59.',
        }
      }
      totalSeconds = hrs * 3600 + mins * 60 + secs
    }
  }

  if (!Number.isSafeInteger(totalSeconds) || totalSeconds < 0) {
    return {
      ok: false,
      code: 'timestamp_invalid',
      message: 'Timestamp must be a non-negative integer.',
    }
  }
  if (totalSeconds > MAX_CHAPTER_SECONDS) {
    return {
      ok: false,
      code: 'timestamp_out_of_range',
      message: `Timestamp cannot exceed ${formatChapterTimestamp(MAX_CHAPTER_SECONDS)} (${MAX_CHAPTER_SECONDS}s).`,
    }
  }
  return { ok: true, seconds: totalSeconds }
}

export type ChapterSequenceCheck =
  | { ok: true }
  | {
      ok: false
      index: number
      code: 'chapters_not_increasing' | 'chapter_title_blank' | 'too_many_chapters'
      message: string
    }

export function validateChapterSequence(
  chapters: readonly VideoChapterPayload[],
): ChapterSequenceCheck {
  if (chapters.length > MAX_VIDEO_CHAPTERS) {
    return {
      ok: false,
      index: MAX_VIDEO_CHAPTERS,
      code: 'too_many_chapters',
      message: `A video demo supports at most ${MAX_VIDEO_CHAPTERS} chapters.`,
    }
  }
  for (let i = 0; i < chapters.length; i += 1) {
    const ch = chapters[i]!
    if (!ch.title || !ch.title.trim()) {
      return {
        ok: false,
        index: i,
        code: 'chapter_title_blank',
        message: `Chapter ${i + 1} requires a non-empty title.`,
      }
    }
    if (i > 0) {
      const prev = chapters[i - 1]!
      if (ch.timestamp_seconds <= prev.timestamp_seconds) {
        return {
          ok: false,
          index: i,
          code: 'chapters_not_increasing',
          message: `Chapter ${i + 1} timestamp (${formatChapterTimestamp(ch.timestamp_seconds)}) must be strictly greater than chapter ${i} (${formatChapterTimestamp(prev.timestamp_seconds)}).`,
        }
      }
    }
  }
  return { ok: true }
}

export type ChapterMutationResult =
  | { ok: true; chapters: VideoChapterPayload[] }
  | {
      ok: false
      field: 'title' | 'timestamp'
      code: string
      message: string
    }

/**
 * Append a new chapter, enforcing strictly increasing time order (refusing any timestamp `<=` the
 * previous chapter's timestamp, matching `VideoDemoContent` in `src/cyberrange/knowledge/models.py`).
 */
export function tryAppendChapter(
  existing: readonly VideoChapterPayload[],
  rawTitle: string,
  rawTimestamp: string | number,
): ChapterMutationResult {
  if (existing.length >= MAX_VIDEO_CHAPTERS) {
    return {
      ok: false,
      field: 'title',
      code: 'too_many_chapters',
      message: `At most ${MAX_VIDEO_CHAPTERS} chapters are allowed.`,
    }
  }
  const title = rawTitle.trim()
  if (!title) {
    return {
      ok: false,
      field: 'title',
      code: 'chapter_title_blank',
      message: 'Chapter title is required.',
    }
  }
  const parsed = parseChapterTimestamp(rawTimestamp)
  if (!parsed.ok) {
    return {
      ok: false,
      field: 'timestamp',
      code: parsed.code,
      message: parsed.message,
    }
  }
  if (existing.length > 0) {
    const last = existing[existing.length - 1]!
    if (parsed.seconds <= last.timestamp_seconds) {
      return {
        ok: false,
        field: 'timestamp',
        code: 'chapters_not_increasing',
        message: `Chapter timestamp (${formatChapterTimestamp(parsed.seconds)}) must be strictly greater than "${last.title}" (${formatChapterTimestamp(last.timestamp_seconds)}).`,
      }
    }
  }
  return {
    ok: true,
    chapters: [...existing, { title, timestamp_seconds: parsed.seconds }],
  }
}

/**
 * Update an existing chapter at `index`, refusing any out-of-order timestamp relative to its neighbors.
 */
export function tryEditChapterAt(
  existing: readonly VideoChapterPayload[],
  index: number,
  rawTitle: string,
  rawTimestamp: string | number,
): ChapterMutationResult {
  if (index < 0 || index >= existing.length) {
    return {
      ok: false,
      field: 'timestamp',
      code: 'chapters_invalid',
      message: 'Chapter row index is out of bounds.',
    }
  }
  const title = rawTitle.trim()
  if (!title) {
    return {
      ok: false,
      field: 'title',
      code: 'chapter_title_blank',
      message: 'Chapter title is required.',
    }
  }
  const parsed = parseChapterTimestamp(rawTimestamp)
  if (!parsed.ok) {
    return {
      ok: false,
      field: 'timestamp',
      code: parsed.code,
      message: parsed.message,
    }
  }
  if (index > 0) {
    const prev = existing[index - 1]!
    if (parsed.seconds <= prev.timestamp_seconds) {
      return {
        ok: false,
        field: 'timestamp',
        code: 'chapters_not_increasing',
        message: `Chapter ${index + 1} timestamp (${formatChapterTimestamp(parsed.seconds)}) must be strictly greater than chapter ${index} (${formatChapterTimestamp(prev.timestamp_seconds)}).`,
      }
    }
  }
  if (index < existing.length - 1) {
    const next = existing[index + 1]!
    if (parsed.seconds >= next.timestamp_seconds) {
      return {
        ok: false,
        field: 'timestamp',
        code: 'chapters_not_increasing',
        message: `Chapter ${index + 1} timestamp (${formatChapterTimestamp(parsed.seconds)}) must be strictly less than chapter ${index + 2} (${formatChapterTimestamp(next.timestamp_seconds)}).`,
      }
    }
  }
  const updated = existing.map((ch, idx) =>
    idx === index ? { title, timestamp_seconds: parsed.seconds } : ch,
  )
  return { ok: true, chapters: updated }
}

export function removeChapterAt(
  existing: readonly VideoChapterPayload[],
  index: number,
): VideoChapterPayload[] {
  if (index < 0 || index >= existing.length) return [...existing]
  return existing.filter((_ch, idx) => idx !== index)
}

export function activeChapterIndexForTime(
  chapters: readonly VideoChapterView[],
  currentTimeSeconds: number,
): number {
  if (!Number.isFinite(currentTimeSeconds) || currentTimeSeconds < 0) return -1
  let active = -1
  for (let i = 0; i < chapters.length; i += 1) {
    if (chapters[i]!.timestamp_seconds <= currentTimeSeconds + 0.05) {
      active = i
    } else {
      break
    }
  }
  return active
}

export interface EditableVideoDemoState {
  videoMode: 'upload' | 'link'
  videoAssetId: string | null
  videoUrl: string
  posterAssetId: string | null
  description: string
  chapters: VideoChapterPayload[]
}

export function hydrateEditableVideoDemo(
  payload: VideoDemoContentPayload | null | undefined,
): EditableVideoDemoState {
  if (!payload) {
    return {
      videoMode: 'upload',
      videoAssetId: null,
      videoUrl: '',
      posterAssetId: null,
      description: '',
      chapters: [],
    }
  }
  const isLink = payload.video?.kind === 'link'
  return {
    videoMode: isLink ? 'link' : 'upload',
    videoAssetId: payload.video?.kind === 'asset' ? (payload.video.asset_id ?? null) : null,
    videoUrl: isLink ? (payload.video?.url ?? '') : '',
    posterAssetId: payload.poster_asset_id ?? null,
    description: payload.description ?? '',
    chapters: (payload.chapters ?? []).map((c) => ({
      title: c.title,
      timestamp_seconds: c.timestamp_seconds,
    })),
  }
}

export function serializeEditableVideoDemo(
  state: EditableVideoDemoState,
): VideoDemoContentPayload {
  let video: VideoDemoContentPayload['video'] = null
  if (state.videoMode === 'upload' && state.videoAssetId) {
    video = { kind: 'asset', asset_id: state.videoAssetId, url: null }
  } else if (state.videoMode === 'link') {
    const safeUrl = safeExternalVideoUrl(state.videoUrl)
    if (safeUrl) {
      video = { kind: 'link', url: safeUrl, asset_id: null }
    }
  }
  return {
    video,
    poster_asset_id: state.posterAssetId ?? null,
    description: state.description,
    chapters: state.chapters.map((c) => ({
      title: c.title,
      timestamp_seconds: c.timestamp_seconds,
    })),
  }
}

export function applyVideoDescriptionToolbar(
  source: string,
  rawStart: number,
  rawEnd: number,
  action: VideoMdToolbarAction,
): { text: string; selectionStart: number; selectionEnd: number } {
  const len = source.length
  const start = Math.max(0, Math.min(len, Math.trunc(rawStart) || 0))
  const end = Math.max(start, Math.min(len, Math.trunc(rawEnd) || 0))
  const before = source.slice(0, start)
  const selected = source.slice(start, end)
  const after = source.slice(end)
  const needsNewline = before.length > 0 && !before.endsWith('\n')

  if (action === 'bold') {
    const inner = selected || 'bold text'
    return {
      text: `${before}**${inner}**${after}`,
      selectionStart: start + 2,
      selectionEnd: start + 2 + inner.length,
    }
  }
  if (action === 'italic') {
    const inner = selected || 'italic text'
    return {
      text: `${before}*${inner}*${after}`,
      selectionStart: start + 1,
      selectionEnd: start + 1 + inner.length,
    }
  }
  if (action === 'link') {
    const label = selected || 'link text'
    const url = 'https://example.invalid'
    const urlStart = start + label.length + 3
    return {
      text: `${before}[${label}](${url})${after}`,
      selectionStart: urlStart,
      selectionEnd: urlStart + url.length,
    }
  }
  if (action === 'code') {
    const inner = selected || 'code'
    return {
      text: `${before}\`${inner}\`${after}`,
      selectionStart: start + 1,
      selectionEnd: start + 1 + inner.length,
    }
  }
  if (action === 'heading') {
    const inner = selected || 'Walkthrough section'
    const prefix = needsNewline ? '\n## ' : '## '
    return {
      text: `${before}${prefix}${inner}${after}`,
      selectionStart: start + prefix.length,
      selectionEnd: start + prefix.length + inner.length,
    }
  }
  if (action === 'list') {
    const lines = (selected || 'Step item').split('\n')
    const formatted = lines.map((l) => (l.startsWith('- ') ? l : `- ${l}`)).join('\n')
    const prefix = needsNewline ? '\n' : ''
    return {
      text: `${before}${prefix}${formatted}${after}`,
      selectionStart: start + prefix.length,
      selectionEnd: start + prefix.length + formatted.length,
    }
  }
  const lines = (selected || 'Key takeaway').split('\n')
  const formatted = lines.map((l) => (l.startsWith('> ') ? l : `> ${l}`)).join('\n')
  const prefix = needsNewline ? '\n' : ''
  return {
    text: `${before}${prefix}${formatted}${after}`,
    selectionStart: start + prefix.length,
    selectionEnd: start + prefix.length + formatted.length,
  }
}
