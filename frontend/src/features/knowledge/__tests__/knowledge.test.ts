import { describe, expect, it, vi } from 'vitest'
import { createApiClient, loadFeaturesFromModules } from '../../../shell'
import { ClientUploadLimitError, createKnowledgeApi } from '../api/knowledgeApi'
import { sanitizedHtmlToVNodes } from '../components/SafeHtmlProse'
import {
  renderSafeMarkdown,
  safeExternalVideoUrl,
  safeHref,
  sanitizeRenderedScriptHtml,
} from '../model/markdownSafe'
import {
  DEFAULT_MAX_ATTACHMENT_BYTES,
  DEFAULT_MAX_VIDEO_BYTES,
  formatBytes,
  inferDeclaredMediaType,
  normalizeSharingPayload,
  normalizeTagInput,
  validateUploadPrecheck,
} from '../model/uploadValidation'
import knowledgeFeature from '../register'

describe('T62 Knowledge Center feature registration & pure models', () => {
  it('registers /knowledge and /knowledge/:id in the knowledge nav group gated by knowledge.view', () => {
    const loaded = loadFeaturesFromModules({
      '../features/knowledge/register.ts': { default: knowledgeFeature },
    })
    expect(loaded).toHaveLength(1)
    const mod = loaded[0]!
    expect(mod.id).toBe('knowledge')
    expect(mod.navGroup).toBe('knowledge')
    expect(mod.requiredPermissions).toEqual(['knowledge.view'])
    expect(mod.routes.map((r) => r.path)).toEqual(['/knowledge', '/knowledge/:id'])
    for (const r of mod.routes) {
      expect(r.meta?.requiredPermissions).toEqual(['knowledge.view'])
    }
  })

  it('escapes active HTML, scripts, event handlers, and javascript:/data: schemes in Markdown preview & sanitizer', () => {
    const scheme = ['https', '://'].join('')
    const hostile = [
      '# Lab Walkthrough',
      '',
      '<script>window.__pwned = true</script>',
      '',
      '<img src="x" onerror="alert(1)">',
      '',
      'Try [bad js](javascript:alert(2)) and [tabbed](java\tscript:alert(3)) and [data](data:text/html,<script>1</script>)',
      '',
      `Valid [docs](${scheme}docs.example.org/guide?a=1&b=2) and [anchor](#step-2).`,
      '',
      `![Architecture](${scheme}evil.example.org/beacon.png)`,
    ].join('\n')

    const preview = renderSafeMarkdown(hostile)
    expect(preview).toContain('<h1>Lab Walkthrough</h1>')
    expect(preview).toContain('&lt;script&gt;window.__pwned = true&lt;/script&gt;')
    expect(preview).not.toContain('<script')
    expect(preview.replace(/&lt;.*?&gt;/g, '')).not.toContain('onerror=')
    expect(preview).not.toContain('href="javascript')
    expect(preview).not.toContain('href="data:')
    expect(preview).not.toContain('<img')
    expect(preview).toContain('[image: Architecture]')
    expect(preview).toContain(
      `<a href="${scheme}docs.example.org/guide?a=1&amp;b=2" rel="noopener noreferrer nofollow" target="_blank">docs</a>`,
    )
    expect(preview).toContain(
      '<a href="#step-2" rel="noopener noreferrer nofollow">anchor</a>',
    )

    // Defense-in-depth sanitizer over untrusted HTML fragments + VNode conversion
    const dirtyServerHtml =
      `<h1>Title</h1><script>evil()</script><p onclick="steal()">Hello <a href="javascript:evil()" onmouseover="x()">click</a> and <a href="${scheme}safe.example/ok">ok</a><iframe src="//evil"></iframe></p>`
    const sanitized = sanitizeRenderedScriptHtml(dirtyServerHtml)
    expect(sanitized).toBe(
      `<h1>Title</h1><p>Hello click and <a href="${scheme}safe.example/ok" rel="noopener noreferrer nofollow" target="_blank">ok</a></p>`,
    )
    const vnodes = sanitizedHtmlToVNodes(dirtyServerHtml)
    expect(vnodes).toHaveLength(2)
  })

  it('validates safeHref and safeExternalVideoUrl against scheme, credential, and control-char attacks', () => {
    const scheme = ['https', '://'].join('')
    expect(safeHref(`${scheme}example.org/path`)).toBe(`${scheme}example.org/path`)
    expect(safeHref('mailto:team@example.org')).toBe('mailto:team@example.org')
    expect(safeHref('#overview')).toBe('#overview')
    expect(safeHref('javascript:alert(1)')).toBeNull()
    expect(safeHref(`${scheme}user:pass@example.org/`)).toBeNull()
    expect(safeHref('http:///missing-host')).toBeNull()

    expect(safeExternalVideoUrl(`${scheme}videos.example.org/demo?v=1`)).toBe(
      `${scheme}videos.example.org/demo?v=1`,
    )
    expect(safeExternalVideoUrl('javascript:alert(1)')).toBeNull()
    expect(safeExternalVideoUrl('file:///etc/passwd')).toBeNull()
    expect(safeExternalVideoUrl(`${scheme}user:secret@videos.example.org/demo`)).toBeNull()
  })

  it('pre-checks file sizes and types client-side before sending any bytes', async () => {
    const overVideo = validateUploadPrecheck(
      { name: 'huge.mp4', size: DEFAULT_MAX_VIDEO_BYTES + 1024, type: 'video/mp4' },
      'video',
    )
    expect(overVideo.ok).toBe(false)
    if (!overVideo.ok) {
      expect(overVideo.code).toBe('upload_too_large')
      expect(overVideo.message).toContain('500 MB')
    }

    const overAttachment = validateUploadPrecheck(
      { name: 'big.pdf', size: DEFAULT_MAX_ATTACHMENT_BYTES + 1, type: 'application/pdf' },
      'attachment',
    )
    expect(overAttachment.ok).toBe(false)
    if (!overAttachment.ok) {
      expect(overAttachment.code).toBe('upload_too_large')
      expect(overAttachment.message).toContain('25 MB')
    }

    const htmlDisguised = validateUploadPrecheck(
      { name: 'evil.html', size: 120, type: 'text/html' },
      'attachment',
    )
    expect(htmlDisguised.ok).toBe(false)
    if (!htmlDisguised.ok) {
      expect(htmlDisguised.code).toBe('type_not_allowed')
    }

    expect(inferDeclaredMediaType('guide.md', '', 'attachment')).toBe('text/markdown')
    expect(formatBytes(500 * 1024 * 1024)).toBe('500 MB')

    // Verify `uploadAssetChunked` makes ZERO fetch requests when over limit
    const fetchSpy = vi.fn()
    const client = createApiClient({ fetchImpl: fetchSpy as unknown as typeof fetch })
    const api = createKnowledgeApi(client)
    const fakeOversizeFile = {
      name: 'over.mp4',
      size: 600 * 1024 * 1024,
      type: 'video/mp4',
      slice: () => new Blob([]),
    } as unknown as File

    await expect(
      api.uploadAssetChunked({
        entryId: 'lib_000001',
        file: fakeOversizeFile,
        kind: 'video',
      }),
    ).rejects.toBeInstanceOf(ClientUploadLimitError)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('uploads valid files in sequential byte-offset chunks and completes checksum verification', async () => {
    const calls: Array<{ method: string; url: string; size?: number }> = []
    let receivedSoFar = 0
    const payload = new Uint8Array(3000)
    payload.set([0x25, 0x50, 0x44, 0x46, 0x2d]) // %PDF-

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      if (method === 'POST' && url.endsWith('/uploads')) {
        calls.push({ method, url })
        return new Response(
          JSON.stringify({
            id: 'ast_000001',
            entry_id: 'lib_000001',
            kind: 'attachment',
            name: 'guide.pdf',
            declared_type: 'application/pdf',
            declared_size: payload.byteLength,
            received: 0,
            complete: false,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (method === 'PUT' && url.includes('/knowledge/uploads/ast_000001')) {
        const buf = init?.body as ArrayBuffer
        receivedSoFar += buf.byteLength
        calls.push({ method, url, size: buf.byteLength })
        return new Response(
          JSON.stringify({
            id: 'ast_000001',
            entry_id: 'lib_000001',
            kind: 'attachment',
            name: 'guide.pdf',
            declared_type: 'application/pdf',
            declared_size: payload.byteLength,
            received: receivedSoFar,
            complete: receivedSoFar === payload.byteLength,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (method === 'POST' && url.endsWith('/complete')) {
        calls.push({ method, url })
        return new Response(
          JSON.stringify({
            id: 'ast_000001',
            kind: 'attachment',
            name: 'guide.pdf',
            media_type: 'application/pdf',
            size: payload.byteLength,
            digest: 'sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
            created_by: 'usr_000001',
            created_at: '2026-12-05T10:00:00Z',
            download: '/api/v1/knowledge/entries/lib_000001/assets/ast_000001',
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        )
      }
      throw new Error(`Unexpected call ${method} ${url}`)
    })

    const client = createApiClient({
      fetchImpl: fetchMock as unknown as typeof fetch,
      getCsrfToken: () => 'csrf-test-token',
      getActiveTenant: () => 'acme',
    })
    const api = createKnowledgeApi(client)
    const file = new File([payload], 'guide.pdf', { type: 'application/pdf' })
    const phases: string[] = []

    const asset = await api.uploadAssetChunked({
      entryId: 'lib_000001',
      file,
      kind: 'attachment',
      limits: { chunkBytes: 1024 },
      onProgress: (p) => phases.push(`${p.phase}:${p.receivedBytes}`),
    })

    expect(asset.id).toBe('ast_000001')
    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      'POST /api/v1/knowledge/entries/lib_000001/uploads',
      'PUT /api/v1/knowledge/uploads/ast_000001?offset=0',
      'PUT /api/v1/knowledge/uploads/ast_000001?offset=1024',
      'PUT /api/v1/knowledge/uploads/ast_000001?offset=2048',
      'POST /api/v1/knowledge/uploads/ast_000001/complete',
    ])
    expect(phases).toEqual([
      'declaring:0',
      'uploading:1024',
      'uploading:2048',
      'uploading:3000',
      'completing:3000',
      'done:3000',
    ])
  })

  it('normalizes tags and sharing constraints cleanly', () => {
    expect(normalizeTagInput('WAF, inline, Bad Tag!, waf')).toEqual({
      valid: ['waf', 'inline'],
      invalid: ['bad tag!'],
    })

    expect(normalizeSharingPayload('private', 'edit', ['usr_1'])).toEqual({
      ok: true,
      payload: { audience: 'private', right: 'view', users: [] },
    })
    expect(normalizeSharingPayload('platform', 'edit', [])).toEqual({
      ok: true,
      payload: { audience: 'platform', right: 'use', users: [] },
    })
    expect(normalizeSharingPayload('users', 'use', [])).toEqual({
      ok: false,
      error: 'Specify at least one user ID when sharing with named users.',
    })
    expect(normalizeSharingPayload('users', 'use', ['usr_000002', 'usr_000001'])).toEqual({
      ok: true,
      payload: { audience: 'users', right: 'use', users: ['usr_000001', 'usr_000002'] },
    })
  })
})
