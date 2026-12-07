import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineComponent, h } from 'vue'
import vue from '@vitejs/plugin-vue'
import { createServer } from 'vite'
import { describe, expect, it, vi } from 'vitest'
import { ApiError, createApiClient, loadFeaturesFromModules } from '../../../shell'
import { ClientUploadLimitError, createKnowledgeApi } from '../api/knowledgeApi'
import { sanitizedHtmlToVNodes } from '../components/SafeHtmlProse'
import {
  KindRegistrationError,
  defineKnowledgeKind,
  discoverKnowledgeKinds,
  getKnowledgeKindModule,
  loadKindsFromModules,
  resolveKnowledgeKinds,
} from '../kinds/registry'
import {
  extractFieldErrorsFromApiError,
  prefillResourcesFromTopology,
  stepForScenarioField,
} from '../model/fieldErrors'
import {
  libraryQueriesEqual,
  parseLibraryQuery,
  serializeLibraryQuery,
} from '../model/libraryQuery'
import {
  renderSafeMarkdown,
  safeExternalVideoUrl,
  safeHref,
  sanitizeRenderedScriptHtml,
} from '../model/markdownSafe'
import {
  DEFAULT_MAX_ATTACHMENT_BYTES,
  DEFAULT_MAX_PRESENTATION_BYTES,
  DEFAULT_MAX_VIDEO_BYTES,
  PPTX_MEDIA_TYPE,
  formatBytes,
  inferDeclaredMediaType,
  normalizeSharingPayload,
  normalizeTagInput,
  validateUploadPrecheck,
} from '../model/uploadValidation'
import knowledgeFeature from '../register'

const DummyKindComponent = defineComponent({
  name: 'DummyKindComponent',
  render: () => h('div', 'dummy-kind'),
})

describe('T62 & T83 Knowledge Center feature registration, kind registry & pure models', () => {
  it('registers /knowledge, /knowledge/:id, and /knowledge/:id/edit gated by knowledge.view', () => {
    const loaded = loadFeaturesFromModules({
      '../features/knowledge/register.ts': { default: knowledgeFeature },
    })
    expect(loaded).toHaveLength(1)
    const mod = loaded[0]!
    expect(mod.id).toBe('knowledge')
    expect(mod.navGroup).toBe('knowledge')
    expect(mod.requiredPermissions).toEqual(['knowledge.view'])
    expect(mod.routes.map((r) => r.path)).toEqual([
      '/knowledge',
      '/knowledge/:id',
      '/knowledge/:id/edit',
    ])
    for (const r of mod.routes) {
      expect(r.meta?.requiredPermissions).toEqual(['knowledge.view'])
    }
  })

  it('auto-discovers kinds/scenario/register.ts and provides fallbacks for pending API kinds (T83 c2)', () => {
    const kinds = discoverKnowledgeKinds()
    expect(kinds.map((k) => k.kind)).toEqual([
      'scenario',
      'blog',
      'presentation',
      'video_demo',
    ])

    const scenarioMod = getKnowledgeKindModule('scenario', kinds)
    expect(scenarioMod.isFallback).toBeUndefined()
    expect(scenarioMod.createMode).toBe('modal')
    expect(scenarioMod.supportsDraft).toBe(false)
    expect(scenarioMod.supportedRights).toEqual(['view', 'use', 'edit'])
    expect(scenarioMod.createModal).toBeTruthy()

    const blogMod = getKnowledgeKindModule('blog', kinds)
    expect(blogMod.isFallback).toBeUndefined()
    expect(blogMod.createMode).toBe('draft')
    expect(blogMod.supportsDraft).toBe(true)
    expect(blogMod.supportedRights).toEqual(['view', 'edit'])

    const videoDemoMod = getKnowledgeKindModule('video_demo', kinds)
    expect(videoDemoMod.isFallback).toBeUndefined()
    expect(videoDemoMod.createMode).toBe('draft')
    expect(videoDemoMod.supportsDraft).toBe(true)
    expect(videoDemoMod.supportedRights).toEqual(['view', 'edit'])

    const presentationMod = getKnowledgeKindModule('presentation', kinds)
    expect(presentationMod.isFallback).toBeUndefined()
    expect(presentationMod.createMode).toBe('draft')
    expect(presentationMod.supportsDraft).toBe(true)
    expect(presentationMod.supportedRights).toEqual(['view', 'edit'])
  })

  it('registers a dummy kind solely by adding a folder under kinds/, with zero other files modified (T83 c2)', async () => {
    // 1. Pure glob loader + fallback override check
    const loaded = loadKindsFromModules({
      './dummy-playbook/register.ts': {
        default: defineKnowledgeKind({
          kind: 'dummy_playbook',
          label: 'Playbook',
          pluralLabel: 'Playbooks',
          icon: 'testcases',
          order: 55,
          card: DummyKindComponent,
          reader: DummyKindComponent,
          editor: DummyKindComponent,
        }),
      },
      './blog/register.ts': {
        default: defineKnowledgeKind({
          kind: 'blog',
          label: 'Blog',
          pluralLabel: 'Blogs',
          icon: 'blog',
          order: 20,
          card: DummyKindComponent,
          reader: DummyKindComponent,
          editor: DummyKindComponent,
        }),
      },
    })
    const merged = resolveKnowledgeKinds(loaded)
    expect(merged.map((k) => k.kind)).toEqual([
      'scenario',
      'blog',
      'presentation',
      'video_demo',
      'dummy_playbook',
    ])
    expect(merged.find((k) => k.kind === 'blog')?.isFallback).toBeUndefined()
    expect(merged.find((k) => k.kind === 'dummy_playbook')?.badgeLabel).toBe('PLAYBOOK')

    // Fail closed on duplicate kind IDs or invalid definitions
    expect(() =>
      loadKindsFromModules({
        './a/register.ts': {
          default: {
            kind: 'dup',
            label: 'A',
            pluralLabel: 'As',
            icon: 'blog',
            card: DummyKindComponent,
            reader: DummyKindComponent,
            editor: DummyKindComponent,
          },
        },
        './b/register.ts': {
          default: {
            kind: 'dup',
            label: 'B',
            pluralLabel: 'Bs',
            icon: 'blog',
            card: DummyKindComponent,
            reader: DummyKindComponent,
            editor: DummyKindComponent,
          },
        },
      }),
    ).toThrow(KindRegistrationError)

    expect(() =>
      loadKindsFromModules({
        './bad/register.ts': { default: { kind: 'Invalid Kind!' } },
      }),
    ).toThrow(KindRegistrationError)

    // 2. Real filesystem + Vite `import.meta.glob` proof: copy `features/knowledge` and `shell`
    //    into an isolated temp workspace, add ONLY `kinds/dummy-runbook/register.ts` (touching
    //    zero existing files), and verify `discoverKnowledgeKinds()` discovers `dummy_runbook`.
    const here = path.dirname(fileURLToPath(import.meta.url))
    const srcRoot = path.resolve(here, '../../..')
    const frontendRoot = path.resolve(srcRoot, '..')
    const tmpRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'kc-kind-glob-'))

    try {
      await fs.symlink(
        path.join(frontendRoot, 'node_modules'),
        path.join(tmpRoot, 'node_modules'),
        'dir',
      )
      await fs.cp(path.join(srcRoot, 'shell'), path.join(tmpRoot, 'src/shell'), { recursive: true })
      await fs.cp(
        path.join(srcRoot, 'features/knowledge'),
        path.join(tmpRoot, 'src/features/knowledge'),
        {
          recursive: true,
          filter: (p) => !p.includes('__tests__'),
        },
      )

      const dummyFolder = path.join(
        tmpRoot,
        'src/features/knowledge/kinds/dummy-runbook',
      )
      await fs.mkdir(dummyFolder, { recursive: true })
      await fs.writeFile(
        path.join(dummyFolder, 'register.ts'),
        [
          "import { defineComponent, h } from 'vue'",
          "import { defineKnowledgeKind } from '../registry'",
          "const C = defineComponent({ name: 'RunbookStub', render: () => h('div', 'runbook') })",
          'export default defineKnowledgeKind({',
          "  kind: 'dummy_runbook',",
          "  label: 'Runbook',",
          "  pluralLabel: 'Runbooks',",
          "  icon: 'audit',",
          '  order: 45,',
          '  card: C,',
          '  reader: C,',
          '  editor: C,',
          '})',
          '',
        ].join('\n'),
        'utf-8',
      )

      const viteServer = await createServer({
        root: tmpRoot,
        logLevel: 'silent',
        plugins: [vue()],
        server: { middlewareMode: true, hmr: false },
        appType: 'custom',
      })
      try {
        const regMod = (await viteServer.ssrLoadModule(
          '/src/features/knowledge/kinds/registry.ts',
        )) as {
          discoverKnowledgeKinds: () => Array<{ kind: string; label: string; pluralLabel: string }>
        }
        const discovered = regMod.discoverKnowledgeKinds()
        expect(discovered.map((k) => k.kind)).toContain('dummy_runbook')
        expect(discovered.map((k) => k.kind)).toContain('scenario')
        const runbook = discovered.find((k) => k.kind === 'dummy_runbook')
        expect(runbook?.label).toBe('Runbook')
        expect(runbook?.pluralLabel).toBe('Runbooks')
      } finally {
        await viteServer.close()
      }
    } finally {
      await fs.rm(tmpRoot, { recursive: true, force: true })
    }
  })

  it('parses and serializes library URL query state cleanly for reload and Back (T83 c1)', () => {
    const parsed = parseLibraryQuery({
      kind: 'blog',
      q: 'firewall tuning',
      category: 'detection',
      product: 'acme-ngfw',
      tag: 'ips',
      difficulty: 'advanced',
      status: 'draft',
      sort: '-updated_at',
      view: 'table',
    })
    expect(parsed).toEqual({
      kind: 'blog',
      q: 'firewall tuning',
      category: 'detection',
      product: 'acme-ngfw',
      tag: 'ips',
      difficulty: 'advanced',
      status: 'draft',
      sort: '-updated_at',
      view: 'table',
    })

    const query = serializeLibraryQuery(parsed)
    expect(query).toEqual({
      kind: 'blog',
      q: 'firewall tuning',
      category: 'detection',
      product: 'acme-ngfw',
      tag: 'ips',
      difficulty: 'advanced',
      status: 'draft',
      sort: '-updated_at',
      view: 'table',
    })

    // Non-publishers cannot coerce URL query into `status=draft`
    const viewerParsed = parseLibraryQuery({ status: 'draft', view: 'invalid' }, { allowNonPublished: false })
    expect(viewerParsed.status).toBe('published')
    expect(viewerParsed.view).toBe('cards')
    expect(serializeLibraryQuery(viewerParsed)).toEqual({})
    expect(libraryQueriesEqual(parsed, parseLibraryQuery(query as Record<string, unknown>))).toBe(true)
  })

  it('maps server ApiErrors to individual fields with stable codes and target wizard steps (T83 c3, c5)', () => {
    const titleSecretErr = new ApiError(
      422,
      'validation_error',
      'title looks like a credential',
      { errors: [{ loc: ['title'], type: 'secret_value_forbidden', msg: 'title looks like a credential' }] },
    )
    const mappedTitle = extractFieldErrorsFromApiError(titleSecretErr)
    expect(mappedTitle.title).toEqual({
      code: 'secret_value_forbidden',
      message: 'title looks like a credential',
    })
    expect(stepForScenarioField(mappedTitle)).toBe(1)

    const unapprovedErr = new ApiError(
      409,
      'scenario_not_approved',
      'scenario has no approved revision',
    )
    const mappedSource = extractFieldErrorsFromApiError(unapprovedErr)
    expect(mappedSource.scenario_id).toEqual({
      code: 'scenario_not_approved',
      message: 'scenario has no approved revision',
    })
    expect(stepForScenarioField(mappedSource)).toBe(0)

    const sharingErr = new ApiError(422, 'users_required', 'a users audience names at least one user')
    const mappedSharing = extractFieldErrorsFromApiError(sharingErr)
    expect(mappedSharing.users?.code).toBe('users_required')
    expect(stepForScenarioField(mappedSharing)).toBe(2)

    const prefill = prefillResourcesFromTopology({
      nodes: [
        { id: 'waf', type: 'vm', placement: { vcpu: 4, memory_mb: 8192, storage_gb: 40 } },
        { id: 'client', type: 'vm', placement: null },
      ],
    })
    expect(prefill).toEqual({
      durationMinutes: 45,
      resources: { vcpu: 6, memory_mb: 10240, storage_gb: 60 },
    })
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

    const validPptx = validateUploadPrecheck(
      { name: 'deck.pptx', size: 2 * 1024 * 1024, type: PPTX_MEDIA_TYPE },
      'document',
    )
    expect(validPptx).toEqual({
      ok: true,
      declaredType: PPTX_MEDIA_TYPE,
      maxBytes: DEFAULT_MAX_PRESENTATION_BYTES,
    })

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

  it('normalizes tags and kind-specific sharing constraints cleanly', () => {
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
    expect(normalizeSharingPayload('tenant', 'use', [], ['view', 'edit'])).toEqual({
      ok: false,
      code: 'use_not_supported_for_kind',
      field: 'right',
      error: 'The "use" right is not offered for this entry kind.',
    })
    expect(normalizeSharingPayload('users', 'use', [])).toEqual({
      ok: false,
      code: 'users_required',
      field: 'users',
      error: 'Specify at least one user ID when sharing with named users.',
    })
    expect(normalizeSharingPayload('users', 'use', ['usr_000002', 'usr_000001'])).toEqual({
      ok: true,
      payload: { audience: 'users', right: 'use', users: ['usr_000001', 'usr_000002'] },
    })
  })
})
