import type { AssetKind, EntryAudience, EntryRight, SharingPayload } from './types'

/** Default operator limits matching `src/cyberrange/knowledge/service.py::Limits` (Decision D12). */
export const DEFAULT_MAX_VIDEO_BYTES = 500 * 1024 * 1024
export const DEFAULT_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
export const DEFAULT_CHUNK_BYTES = 512 * 1024

export const ALLOWED_VIDEO_TYPES = new Set(['video/mp4', 'video/webm', 'video/ogg'])
export const ALLOWED_ATTACHMENT_TYPES = new Set([
  'application/pdf',
  'image/png',
  'image/jpeg',
  'image/gif',
  'text/plain',
  'text/markdown',
  'text/csv',
])

export const TAG_PATTERN = /^[a-z0-9][a-z0-9_.-]{0,39}$/
export const USER_REF_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/

export interface KnowledgeUploadLimits {
  maxVideoBytes: number
  maxAttachmentBytes: number
  chunkBytes: number
}

declare global {
  interface Window {
    __CYBERRANGE_KNOWLEDGE_LIMITS__?: Partial<KnowledgeUploadLimits>
  }
}

export function resolveKnowledgeLimits(
  overrides?: Partial<KnowledgeUploadLimits>,
): KnowledgeUploadLimits {
  const runtime =
    typeof window !== 'undefined' && window.__CYBERRANGE_KNOWLEDGE_LIMITS__
      ? window.__CYBERRANGE_KNOWLEDGE_LIMITS__
      : undefined
  return {
    maxVideoBytes: overrides?.maxVideoBytes ?? runtime?.maxVideoBytes ?? DEFAULT_MAX_VIDEO_BYTES,
    maxAttachmentBytes:
      overrides?.maxAttachmentBytes ?? runtime?.maxAttachmentBytes ?? DEFAULT_MAX_ATTACHMENT_BYTES,
    chunkBytes: overrides?.chunkBytes ?? runtime?.chunkBytes ?? DEFAULT_CHUNK_BYTES,
  }
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  const kb = bytes / 1024
  if (kb < 1024) return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`
  const mb = kb / 1024
  if (mb < 1024) {
    const rounded = Number(mb.toFixed(1))
    return `${Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)} MB`
  }
  const gb = mb / 1024
  return `${gb.toFixed(2)} GB`
}

const EXTENSION_MIME_MAP: Readonly<Record<string, string>> = {
  mp4: 'video/mp4',
  m4v: 'video/mp4',
  webm: 'video/webm',
  ogg: 'video/ogg',
  ogv: 'video/ogg',
  pdf: 'application/pdf',
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  txt: 'text/plain',
  log: 'text/plain',
  md: 'text/markdown',
  markdown: 'text/markdown',
  csv: 'text/csv',
}

export function inferDeclaredMediaType(
  fileName: string,
  browserMime: string,
  kind: AssetKind,
): string {
  const normalizedMime = browserMime.split(';')[0]?.trim().toLowerCase() ?? ''
  const allowedSet = kind === 'video' ? ALLOWED_VIDEO_TYPES : ALLOWED_ATTACHMENT_TYPES
  if (normalizedMime && allowedSet.has(normalizedMime)) {
    return normalizedMime
  }
  const dotIdx = fileName.lastIndexOf('.')
  const ext = dotIdx >= 0 ? fileName.slice(dotIdx + 1).toLowerCase() : ''
  const byExt = EXTENSION_MIME_MAP[ext]
  if (byExt && allowedSet.has(byExt)) {
    return byExt
  }
  return normalizedMime || 'application/octet-stream'
}

export interface FileLikeMetadata {
  name: string
  size: number
  type: string
}

export type UploadPrecheckResult =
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

/**
 * Client-side upload pre-check (T62 Criterion 4, Invariant 14):
 * checks size against the configured limit and media type against the closed allow-list
 * BEFORE a single byte or HTTP request is sent over the network.
 */
export function validateUploadPrecheck(
  file: FileLikeMetadata,
  kind: AssetKind,
  limits?: Partial<KnowledgeUploadLimits>,
): UploadPrecheckResult {
  const resolved = resolveKnowledgeLimits(limits)
  const maxBytes = kind === 'video' ? resolved.maxVideoBytes : resolved.maxAttachmentBytes
  const label = kind === 'video' ? 'video' : 'attachment'

  if (!file || file.size < 1) {
    return {
      ok: false,
      code: 'upload_empty',
      message: `Selected ${label} file is empty (0 B). Choose a non-empty file.`,
      maxBytes,
    }
  }

  if (file.size > maxBytes) {
    return {
      ok: false,
      code: 'upload_too_large',
      message: `Selected file (${formatBytes(file.size)}) exceeds the maximum ${label} upload limit of ${formatBytes(maxBytes)} (${maxBytes.toLocaleString('en-US')} bytes). Nothing was sent.`,
      maxBytes,
    }
  }

  const declaredType = inferDeclaredMediaType(file.name, file.type, kind)
  const allowed = kind === 'video' ? ALLOWED_VIDEO_TYPES : ALLOWED_ATTACHMENT_TYPES
  if (!allowed.has(declaredType)) {
    const allowedText =
      kind === 'video'
        ? 'MP4, WebM, or Ogg video'
        : 'PDF, PNG, JPEG, GIF, or plain text (.txt, .md, .csv)'
    return {
      ok: false,
      code: 'type_not_allowed',
      message: `File type "${declaredType}" is not allowed for ${label} uploads. Allowed types: ${allowedText}.`,
      maxBytes,
    }
  }

  return {
    ok: true,
    declaredType,
    maxBytes,
  }
}

export function normalizeTagInput(raw: string): { valid: string[]; invalid: string[] } {
  const tokens = raw
    .split(',')
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean)
  const seen = new Set<string>()
  const valid: string[] = []
  const invalid: string[] = []
  for (const token of tokens) {
    if (seen.has(token)) continue
    seen.add(token)
    if (TAG_PATTERN.test(token)) valid.push(token)
    else invalid.push(token)
  }
  return { valid, invalid }
}

/**
 * Normalize sharing payload to match `EntrySharing` model invariants (`src/cyberrange/knowledge/models.py`).
 */
export function normalizeSharingPayload(
  audience: EntryAudience,
  right: EntryRight,
  usersList: readonly string[],
): { ok: true; payload: SharingPayload } | { ok: false; error: string } {
  if (audience === 'private') {
    return {
      ok: true,
      payload: { audience: 'private', right: 'view', users: [] },
    }
  }
  if (audience === 'platform') {
    const safeRight: EntryRight = right === 'edit' ? 'use' : right
    return {
      ok: true,
      payload: { audience: 'platform', right: safeRight, users: [] },
    }
  }
  if (audience === 'users') {
    const cleaned = Array.from(
      new Set(usersList.map((u) => u.trim()).filter((u) => u.length > 0)),
    ).sort()
    if (cleaned.length === 0) {
      return {
        ok: false,
        error: 'Specify at least one user ID when sharing with named users.',
      }
    }
    const bad = cleaned.find((u) => !USER_REF_PATTERN.test(u))
    if (bad) {
      return {
        ok: false,
        error: `Invalid user identifier "${bad}". Use valid user IDs (e.g. usr_000002).`,
      }
    }
    return {
      ok: true,
      payload: { audience: 'users', right, users: cleaned },
    }
  }
  return {
    ok: true,
    payload: { audience: 'tenant', right, users: [] },
  }
}
