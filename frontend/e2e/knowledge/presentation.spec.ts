import fs from 'node:fs/promises'
import zlib from 'node:zlib'
import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const AUTHOR_LOGIN = 'author'
const OUTSIDER_LOGIN = 'outsider'
const USER_PASS = 'Another-Strong-Pass-7'

const PPTX_MIME =
  'application/vnd.openxmlformats-officedocument.presentationml.presentation'

/** Valid 1x1 RGB PNG image (67 bytes, passes PNG magic-byte content sniffing & renders in <img>). */
const VALID_PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC'

// ---------------------------------------------------------------------------
// Pure in-memory PKZIP & ECMA-376 (.pptx) builder (zero binary files in repo!)
// ---------------------------------------------------------------------------

const CRC32_TABLE = (() => {
  const table = new Uint32Array(256)
  for (let i = 0; i < 256; i += 1) {
    let c = i
    for (let k = 0; k < 8; k += 1) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    }
    table[i] = c >>> 0
  }
  return table
})()

function crc32(buf: Buffer): number {
  let crc = 0xffffffff
  for (let i = 0; i < buf.length; i += 1) {
    crc = CRC32_TABLE[(crc ^ buf[i]!) & 0xff]! ^ (crc >>> 8)
  }
  return (crc ^ 0xffffffff) >>> 0
}

interface ZipEntrySpec {
  name: string
  data: Buffer
}

function buildZipBuffer(entries: readonly ZipEntrySpec[]): Buffer {
  const localParts: Buffer[] = []
  const centralParts: Buffer[] = []
  let offset = 0

  for (const entry of entries) {
    const nameBuf = Buffer.from(entry.name, 'utf-8')
    const uncompressed = entry.data
    const compressed = zlib.deflateRawSync(uncompressed)
    const checksum = crc32(uncompressed)

    const localHeader = Buffer.alloc(30)
    localHeader.writeUInt32LE(0x04034b50, 0) // PK\x03\x04
    localHeader.writeUInt16LE(20, 4) // version needed (2.0)
    localHeader.writeUInt16LE(0, 6) // general purpose bit flag
    localHeader.writeUInt16LE(8, 8) // compression method: deflate
    localHeader.writeUInt16LE(0, 10) // mod time
    localHeader.writeUInt16LE(0, 12) // mod date
    localHeader.writeUInt32LE(checksum, 14)
    localHeader.writeUInt32LE(compressed.length, 18)
    localHeader.writeUInt32LE(uncompressed.length, 22)
    localHeader.writeUInt16LE(nameBuf.length, 26)
    localHeader.writeUInt16LE(0, 28) // extra length

    localParts.push(localHeader, nameBuf, compressed)

    const centralHeader = Buffer.alloc(46)
    centralHeader.writeUInt32LE(0x02014b50, 0) // PK\x01\x02
    centralHeader.writeUInt16LE(20, 4) // version made by
    centralHeader.writeUInt16LE(20, 6) // version needed
    centralHeader.writeUInt16LE(0, 8) // flags
    centralHeader.writeUInt16LE(8, 10) // compression method: deflate
    centralHeader.writeUInt16LE(0, 12) // mod time
    centralHeader.writeUInt16LE(0, 14) // mod date
    centralHeader.writeUInt32LE(checksum, 16)
    centralHeader.writeUInt32LE(compressed.length, 20)
    centralHeader.writeUInt32LE(uncompressed.length, 24)
    centralHeader.writeUInt16LE(nameBuf.length, 28)
    centralHeader.writeUInt16LE(0, 30) // extra length
    centralHeader.writeUInt16LE(0, 32) // comment length
    centralHeader.writeUInt16LE(0, 34) // disk number
    centralHeader.writeUInt16LE(0, 36) // internal file attrs
    centralHeader.writeUInt32LE(0, 38) // external file attrs
    centralHeader.writeUInt32LE(offset, 42) // local header offset

    centralParts.push(centralHeader, nameBuf)
    offset += localHeader.length + nameBuf.length + compressed.length
  }

  const centralDir = Buffer.concat(centralParts)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054b50, 0) // PK\x05\x06
  eocd.writeUInt16LE(0, 4) // disk number
  eocd.writeUInt16LE(0, 6) // disk with central dir
  eocd.writeUInt16LE(entries.length, 8)
  eocd.writeUInt16LE(entries.length, 10)
  eocd.writeUInt32LE(centralDir.length, 12)
  eocd.writeUInt32LE(offset, 16)
  eocd.writeUInt16LE(0, 20) // comment length

  return Buffer.concat([...localParts, centralDir, eocd])
}

function escapeXml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;')
}

interface SyntheticSlideSpec {
  title: string
  notes?: string
}

function buildPptxBuffer(opts: {
  slides: readonly SyntheticSlideSpec[]
  includeThumbnail?: boolean
  extraEntries?: readonly ZipEntrySpec[]
}): Buffer {
  const slides = opts.slides
  const ctOverrides: string[] = [
    '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>',
  ]
  for (let i = 0; i < slides.length; i += 1) {
    const idx = i + 1
    ctOverrides.push(
      `<Override PartName="/ppt/slides/slide${idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>`,
    )
    if (slides[i]?.notes) {
      ctOverrides.push(
        `<Override PartName="/ppt/notesSlides/notesSlide${idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>`,
      )
    }
  }

  const contentTypesXml =
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
    '<Default Extension="xml" ContentType="application/xml"/>' +
    '<Default Extension="png" ContentType="image/png"/>' +
    ctOverrides.join('') +
    '</Types>'

  const rootRels: string[] = [
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>',
  ]
  if (opts.includeThumbnail) {
    rootRels.push(
      '<Relationship Id="rIdThumb" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="docProps/thumbnail.png"/>',
    )
  }
  const rootRelsXml =
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
    rootRels.join('') +
    '</Relationships>'

  const sldIds: string[] = []
  const presRels: string[] = []
  for (let i = 0; i < slides.length; i += 1) {
    const idx = i + 1
    const rid = `rIdSlide${idx}`
    sldIds.push(`<p:sldId id="${255 + idx}" r:id="${rid}"/>`)
    presRels.push(
      `<Relationship Id="${rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide${idx}.xml"/>`,
    )
  }

  const presentationXml =
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' +
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' +
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">' +
    `<p:sldIdLst>${sldIds.join('')}</p:sldIdLst>` +
    '</p:presentation>'

  const presRelsXml =
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
    presRels.join('') +
    '</Relationships>'

  const entries: ZipEntrySpec[] = [
    { name: '[Content_Types].xml', data: Buffer.from(contentTypesXml, 'utf-8') },
    { name: '_rels/.rels', data: Buffer.from(rootRelsXml, 'utf-8') },
    { name: 'ppt/presentation.xml', data: Buffer.from(presentationXml, 'utf-8') },
    { name: 'ppt/_rels/presentation.xml.rels', data: Buffer.from(presRelsXml, 'utf-8') },
  ]

  for (let i = 0; i < slides.length; i += 1) {
    const idx = i + 1
    const slide = slides[i]!
    const slideXml =
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
      '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' +
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' +
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">' +
      '<p:cSld><p:spTree>' +
      '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr/>' +
      '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>' +
      `<p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>${escapeXml(slide.title)}</a:t></a:r></a:p></p:txBody></p:sp>` +
      '</p:spTree></p:cSld></p:sld>'
    entries.push({ name: `ppt/slides/slide${idx}.xml`, data: Buffer.from(slideXml, 'utf-8') })

    if (slide.notes) {
      const notesParas = slide.notes
        .split('\n')
        .map((line) => `<a:p><a:r><a:t>${escapeXml(line)}</a:t></a:r></a:p>`)
        .join('')
      const notesXml =
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' +
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">' +
        '<p:cSld><p:spTree>' +
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder"/><p:cNvSpPr/>' +
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>' +
        `<p:spPr/><p:txBody><a:bodyPr/>${notesParas}</p:txBody></p:sp>` +
        '</p:spTree></p:cSld></p:notes>'
      entries.push({
        name: `ppt/notesSlides/notesSlide${idx}.xml`,
        data: Buffer.from(notesXml, 'utf-8'),
      })

      const slideRelsXml =
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        `<Relationship Id="rIdNotes1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide${idx}.xml"/>` +
        '</Relationships>'
      entries.push({
        name: `ppt/slides/_rels/slide${idx}.xml.rels`,
        data: Buffer.from(slideRelsXml, 'utf-8'),
      })
    }
  }

  if (opts.includeThumbnail) {
    entries.push({
      name: 'docProps/thumbnail.png',
      data: Buffer.from(VALID_PNG_BASE64, 'base64'),
    })
  }

  if (opts.extraEntries) {
    entries.push(...opts.extraEntries)
  }

  return buildZipBuffer(entries)
}

// ---------------------------------------------------------------------------
// Shared E2E helpers (WCAG A/AA in both themes, labels, zero external network)
// ---------------------------------------------------------------------------

function trackExternalRequests(page: Page): string[] {
  const external: string[] = []
  page.on('request', (req) => {
    const url = new URL(req.url())
    if (url.protocol === 'data:' || url.protocol === 'blob:') return
    if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') {
      external.push(req.url())
    }
  })
  return external
}

async function assertAccessible(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    results.violations,
    results.violations.map((v) => `${v.id}: ${v.help} (${v.nodes.length} nodes)`).join('\n'),
  ).toEqual([])
}

async function assertAccessibleInBothThemes(page: Page) {
  await assertAccessible(page)
  await page.getByTestId('shell-user-menu').click()
  await page.getByTestId('theme-toggle').click()
  const toggledTheme = await page.locator('html').getAttribute('data-theme')
  expect(toggledTheme).toBeTruthy()
  await assertAccessible(page)
  await page.getByTestId('shell-user-menu').click()
  await page.getByTestId('theme-toggle').click()
}

async function assertEveryFormControlProgrammaticallyLabeled(page: Page) {
  const unlabeled = await page.evaluate(() => {
    const controls = Array.from(
      document.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(
        'input:not([type="hidden"]), select, textarea',
      ),
    )
    const bad: string[] = []
    for (const el of controls) {
      if (el.getAttribute('aria-hidden') === 'true') continue
      const style = window.getComputedStyle(el)
      if (style.display === 'none' || style.visibility === 'hidden') continue
      const hasHtmlLabel = Boolean(
        el.labels && el.labels.length > 0 && el.labels[0]?.textContent?.trim(),
      )
      const ariaLabel = el.getAttribute('aria-label')?.trim()
      const ariaLabelledBy = el.getAttribute('aria-labelledby')?.trim()
      const hasAriaLabelledBy = Boolean(
        ariaLabelledBy &&
          ariaLabelledBy
            .split(/\s+/)
            .some((id) => Boolean(document.getElementById(id)?.textContent?.trim())),
      )
      if (!hasHtmlLabel && !ariaLabel && !hasAriaLabelledBy) {
        bad.push(
          `${el.tagName.toLowerCase()}#${el.id || '(no-id)'}[data-testid="${el.dataset.testid ?? ''}"]`,
        )
      }
    }
    return bad
  })
  expect(unlabeled, `Unlabeled controls: ${unlabeled.join(', ')}`).toEqual([])
}

async function signInViaUi(page: Page, login: string, password: string) {
  await page.goto('/sign-in')
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

async function bearerTokenFor(
  request: APIRequestContext,
  login: string,
  password: string,
): Promise<{ token: string; userId: string }> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok(), await res.text()).toBeTruthy()
  const body = (await res.json()) as { token: string; user: { id: string } }
  return { token: body.token, userId: body.user.id }
}

async function ensureColleagueViewer(
  request: APIRequestContext,
  adminToken: string,
  loginName: string,
): Promise<{ login: string; userId: string }> {
  const inviteRes = await request.post('/api/v1/users', {
    headers: { Authorization: `Bearer ${adminToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: {
      login: loginName,
      display_name: 'Morgan DeckReader',
      email: `${loginName}@acme.invalid`,
    },
  })
  expect(inviteRes.ok(), await inviteRes.text()).toBeTruthy()
  const invited = (await inviteRes.json()) as {
    user: { id: string }
    invitation: { token: string }
  }

  const acceptRes = await request.post('/api/v1/auth/accept-invitation', {
    data: { token: invited.invitation.token, password: USER_PASS },
  })
  expect(acceptRes.ok(), await acceptRes.text()).toBeTruthy()

  const assignRes = await request.post('/api/v1/rbac/assignments', {
    headers: { Authorization: `Bearer ${adminToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: {
      user_id: invited.user.id,
      role: 'viewer',
      scope: 'tenant',
    },
  })
  expect(assignRes.ok(), await assignRes.text()).toBeTruthy()
  return { login: loginName, userId: invited.user.id }
}

test.describe('T85 Presentation Uploader, Outline Viewer & PDF Rendition UI (c1–c5)', () => {
  test('refuses a macro-enabled .pptx deck with server reason & code and creates/stores nothing (T85 c2, c5)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const authorAuth = await bearerTokenFor(request, AUTHOR_LOGIN, USER_PASS)

    // Dynamically generate a macro-enabled OOXML deck containing ppt/vbaProject.bin (no real macro bytecode)
    const macroDeckBuffer = buildPptxBuffer({
      slides: [{ title: 'Macro Deck Attempt', notes: 'Should be rejected before storing.' }],
      extraEntries: [{ name: 'ppt/vbaProject.bin', data: Buffer.from('STUB-NO-MACRO', 'utf-8') }],
    })

    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto('/knowledge')
    await expect(page.getByTestId('knowledge-library-view')).toBeVisible()

    await page.getByTestId('split-toggle').click()
    await page.getByTestId('split-item-presentation').click()

    await expect(page).toHaveURL(/\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/)
    const draftEntryId = /\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/.exec(page.url())![1]!
    await expect(page.getByTestId('presentation-editor')).toBeVisible()
    await expect(page.getByTestId('pres-editor-outline-empty')).toBeVisible()

    // Upload macro-enabled deck -> server refuses with `office_macro_forbidden` and clear message!
    const deckDropInput = page
      .getByTestId('pres-deck-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
    await deckDropInput.setInputFiles({
      name: 'macro-briefing.pptx',
      mimeType: PPTX_MIME,
      buffer: macroDeckBuffer,
    })

    await expect(page.getByTestId('pres-deck-server-error')).toBeVisible()
    await expect(page.getByTestId('pres-deck-server-error-code')).toHaveText(
      'office_macro_forbidden',
    )
    await expect(page.getByTestId('pres-deck-server-error')).toContainText(/macro|vba/i)

    // Nothing was attached in the UI
    await expect(page.getByTestId('pres-deck-attached')).toHaveCount(0)
    await expect(page.getByTestId('pres-editor-outline-empty')).toBeVisible()

    // Verify via API that ZERO assets were stored on the entry and ZERO published versions exist
    const assetsRes = await request.get(`/api/v1/knowledge/entries/${draftEntryId}/assets`, {
      headers: { Authorization: `Bearer ${authorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    expect(assetsRes.ok()).toBeTruthy()
    expect(((await assetsRes.json()) as { items: unknown[] }).items).toEqual([])

    const versionsRes = await request.get(`/api/v1/knowledge/entries/${draftEntryId}/versions`, {
      headers: { Authorization: `Bearer ${authorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    expect(versionsRes.ok()).toBeTruthy()
    expect(((await versionsRes.json()) as { items: unknown[] }).items).toEqual([])

    // Error state passes accessibility checks in both themes
    await assertEveryFormControlProgrammaticallyLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Delete the empty draft cleanly via confirmation dialog and verify it is completely gone
    await page.getByTestId('workspace-delete-draft-btn').click()
    await page.getByTestId('confirm-accept').click()
    await expect(page).toHaveURL(/\/knowledge$/)

    const deletedCheck = await request.get(`/api/v1/knowledge/entries/${draftEntryId}`, {
      headers: { Authorization: `Bearer ${authorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    expect(deletedCheck.status()).toBe(404)
    expect(external).toEqual([])
  })

  test('uploads generated .pptx deck with thumbnail & PDF rendition, renders outline/notes/search, publishes v1, verifies audience download & outsider 404, replaces deck for v2 while keeping v1 listed & downloadable, and passes WCAG A/AA + keyboard checks (T85 c1, c3, c4, c5)', async ({
    browser,
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const adminAuth = await bearerTokenFor(request, ADMIN_LOGIN, ADMIN_PASS)
    const colleague = await ensureColleagueViewer(
      request,
      adminAuth.token,
      `t85_reader_${Date.now()}`,
    )

    // Dynamically generate v1 .pptx (3 slides + speaker notes + embedded PNG thumbnail)
    const deckV1Buffer = buildPptxBuffer({
      slides: [
        {
          title: 'Zero Trust Micro-Segmentation',
          notes: 'Establish default-deny East-West policy across isolated cyber range zones.',
        },
        {
          title: 'Packet Capture Triage',
          notes: 'Correlate Zeek flow telemetry with Suricata EVE alerts.',
        },
        {
          title: 'Automated Containment Playbook',
          notes: '',
        },
      ],
      includeThumbnail: true,
    })

    // Dynamically generate v2 .pptx (4 slides + updated titles/notes + embedded PNG thumbnail)
    const deckV2Buffer = buildPptxBuffer({
      slides: [
        {
          title: 'Zero Trust Micro-Segmentation (v2)',
          notes: 'Updated v2 micro-perimeter policy matrix.',
        },
        {
          title: 'Packet Capture Triage (v2)',
          notes: 'Updated v2 Suricata & Zeek correlation pipeline.',
        },
        {
          title: 'Automated Containment Playbook (v2)',
          notes: 'Added WireGuard peer quarantine runbook.',
        },
        {
          title: 'Post-Incident Evidence Verification',
          notes: 'Verify SHA-256 scorecard chain integrity.',
        },
      ],
      includeThumbnail: true,
    })

    const pdfRenditionBuffer = Buffer.from(
      '%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n% NGFW POC Deck PDF Rendition\n%%EOF\n',
      'utf-8',
    )

    // 1. Sign in as author and create a new Presentation draft from `+ New -> Presentation`
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto('/knowledge')
    await expect(page.getByTestId('knowledge-library-view')).toBeVisible()

    await page.getByTestId('split-toggle').click()
    await page.getByTestId('split-item-presentation').click()

    await expect(page).toHaveURL(/\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/)
    const presEntryId = /\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/.exec(page.url())![1]!
    await expect(page.getByTestId('presentation-editor')).toBeVisible()

    // 2. Client-side pre-upload size limit check BEFORE sending a single byte! (A4.7, c1)
    let uploadRequestsCount = 0
    const countUploadsListener = (req: { url: () => string; method: () => string }) => {
      if (req.method() === 'POST' && req.url().includes('/uploads')) {
        uploadRequestsCount += 1
      }
    }
    page.on('request', countUploadsListener)
    await page.evaluate(() => {
      window.__CYBERRANGE_KNOWLEDGE_LIMITS__ = { maxPresentationBytes: 1024 }
    })

    const deckDropInput = page
      .getByTestId('pres-deck-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
    await deckDropInput.setInputFiles({
      name: 'oversize-deck.pptx',
      mimeType: PPTX_MIME,
      buffer: Buffer.alloc(2048, 0x50),
    })

    await expect(page.getByTestId('pres-deck-limit-error')).toBeVisible()
    await expect(page.getByTestId('pres-deck-limit-error')).toContainText('1.0 KB')
    await expect(page.getByTestId('pres-deck-limit-code')).toHaveText('upload_too_large')
    expect(uploadRequestsCount).toBe(0)

    await page.evaluate(() => {
      delete window.__CYBERRANGE_KNOWLEDGE_LIMITS__
    })
    page.off('request', countUploadsListener)

    // 3. Upload v1 .pptx deck -> exercise progress bar, Cancel, and Retry -> inspect immediate outline! (c1, c4)
    let holdCompleteOnce = true
    let releaseCompleteGate = null as (() => void) | null
    await page.route('**/api/v1/knowledge/uploads/*/complete', async (route) => {
      if (holdCompleteOnce) {
        await new Promise<void>((resolve) => {
          releaseCompleteGate = resolve
        })
        if (!holdCompleteOnce) {
          await route.abort()
          return
        }
      }
      await route.continue()
    })

    await deckDropInput.setInputFiles({
      name: 'ngfw-poc-v1.pptx',
      mimeType: PPTX_MIME,
      buffer: deckV1Buffer,
    })

    await expect(page.getByTestId('pres-deck-progress')).toBeVisible()
    await expect(page.getByTestId('pres-deck-progress').getByRole('progressbar')).toBeVisible()
    await page.getByTestId('pres-deck-cancel-btn').click()
    holdCompleteOnce = false
    releaseCompleteGate?.()

    await expect(page.getByTestId('pres-deck-cancelled')).toBeVisible()
    await expect(page.getByTestId('pres-deck-retry-btn')).toBeVisible()

    await page.unroute('**/api/v1/knowledge/uploads/*/complete')
    await page.getByTestId('pres-deck-retry-btn').click()

    // Immediately after server accepts the deck: slide count, titles, notes, and embedded thumbnail appear!
    await expect(page.getByTestId('pres-deck-attached')).toContainText('ngfw-poc-v1.pptx')
    await expect(page.getByTestId('pres-deck-slides-chip')).toHaveText('3 slides')
    await expect(page.getByTestId('pres-outline-slide-count')).toHaveText('3 slides')
    await expect(page.getByTestId('pres-slide-title-1')).toHaveText(
      'Zero Trust Micro-Segmentation',
    )
    await expect(page.getByTestId('pres-slide-title-2')).toHaveText('Packet Capture Triage')
    await expect(page.getByTestId('pres-slide-title-3')).toHaveText(
      'Automated Containment Playbook',
    )
    await expect(page.getByTestId('pres-slide-no-notes-3')).toHaveText('No speaker notes')

    // Embedded thumbnail loaded via authenticated `blob:` URL
    const editorThumb = page.getByTestId('pres-outline-thumbnail')
    await expect(editorThumb).toBeVisible()
    expect(await editorThumb.getAttribute('src')).toMatch(/^blob:/)

    // Expand speaker notes by keyboard (`Focus` + `Enter`) in Editor (c1, c4, c5)
    const slide1Toggle = page.getByTestId('pres-slide-notes-toggle-1')
    await expect(slide1Toggle).toHaveAttribute('aria-expanded', 'false')
    await slide1Toggle.focus()
    await page.keyboard.press('Enter')
    await expect(slide1Toggle).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByTestId('pres-slide-notes-1')).toContainText(
      'Establish default-deny East-West policy',
    )

    // 4. Add optional PDF rendition (`application/pdf`) (c3)
    const pdfDropInput = page
      .getByTestId('pres-pdf-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
    await pdfDropInput.setInputFiles({
      name: 'ngfw-poc-v1-handout.pdf',
      mimeType: 'application/pdf',
      buffer: pdfRenditionBuffer,
    })
    await expect(page.getByTestId('pres-pdf-attached')).toContainText('ngfw-poc-v1-handout.pdf')

    // Accessibility & programmatic labels check on populated Presentation Editor in BOTH light & dark themes! (c5)
    await assertEveryFormControlProgrammaticallyLabeled(page)
    await assertAccessibleInBothThemes(page)

    // 5. Fill Details & Sharing (tenant audience), Save draft, Preview, and Publish v1 by keyboard! (c1, c5)
    await page.getByTestId('workspace-title-input').fill('NGFW Zero Trust POC Briefing')
    await page
      .getByTestId('workspace-summary-input')
      .fill('Architecture deck and speaker guide for East-West NGFW segmentation.')
    await page
      .getByTestId('workspace-products-field')
      .locator('input')
      .fill('acme-ngfw')
    await page.keyboard.press('Enter')
    await page.getByTestId('workspace-change-note-input').fill('Initial v1 deck with PDF handout')

    await page.getByTestId('workspace-audience-select').selectOption('tenant')
    await page.getByTestId('workspace-right-select').selectOption('view')
    await page.getByTestId('workspace-save-sharing-btn').click()

    // Preview staged presentation before publishing
    await page.getByTestId('workspace-preview-btn').click()
    await expect(page.getByTestId('presentation-reader')).toBeVisible()
    await expect(page.getByTestId('pres-reader-slide-count')).toHaveText('3 slides')
    await expect(page.getByTestId('pres-download-pptx-btn')).toBeVisible()
    await expect(page.getByTestId('pres-download-pdf-btn')).toBeVisible()
    await page.getByTestId('workspace-preview-btn').click()

    // Publish v1 using keyboard activation on Publish button
    await page.getByTestId('workspace-publish-btn').focus()
    await page.keyboard.press('Enter')

    await expect(page).toHaveURL(new RegExp(`/knowledge/${presEntryId}$`))
    await expect(page.getByTestId('entry-status-badge')).toContainText('Published')
    await expect(page.getByTestId('entry-version-badge')).toContainText('v1')
    await expect(page.getByTestId('presentation-reader')).toBeVisible()

    // Accessibility & programmatic labels check on published Presentation Reader in BOTH themes (c5)
    await assertEveryFormControlProgrammaticallyLabeled(page)
    await assertAccessibleInBothThemes(page)

    // 6. Reader INSIDE audience (`colleague` in `acme` tenant) opens presentation, searches outline, expands notes, and downloads PPTX & PDF! (c1, c3, c4, c5)
    const colleagueCtx = await browser.newContext()
    const colleaguePage = await colleagueCtx.newPage()
    const colleagueExternal = trackExternalRequests(colleaguePage)
    await signInViaUi(colleaguePage, colleague.login, USER_PASS)

    await colleaguePage.goto('/knowledge')
    await colleaguePage.getByTestId('tab-presentation').click()
    await expect(colleaguePage.getByTestId(`kc-card-${presEntryId}`)).toBeVisible()
    await expect(colleaguePage.getByTestId(`kc-card-kind-${presEntryId}`)).toContainText(
      'PRESENTATION',
    )
    await expect(colleaguePage.getByTestId(`kc-card-slides-${presEntryId}`)).toHaveText('3 slides')
    await colleaguePage.getByTestId(`kc-card-open-${presEntryId}`).click()

    await expect(colleaguePage.getByTestId('presentation-reader')).toBeVisible()
    await expect(colleaguePage.getByTestId('workspace-edit-btn')).toHaveCount(0)
    await expect(colleaguePage.getByTestId('pres-reader-slide-count')).toHaveText('3 slides')

    // Never renders Office or PDF documents inline
    await expect(
      colleaguePage.getByTestId('presentation-reader').locator('iframe, embed, object'),
    ).toHaveCount(0)

    // Thumbnail is displayed via authenticated blob URL
    const readerThumb = colleaguePage.getByTestId('pres-outline-thumbnail')
    await expect(readerThumb).toBeVisible()
    expect(await readerThumb.getAttribute('src')).toMatch(/^blob:/)

    // Keyboard-operated speaker notes toggle + search within outline (c4, c5)
    const readerSlide1Toggle = colleaguePage.getByTestId('pres-slide-notes-toggle-1')
    await readerSlide1Toggle.focus()
    await colleaguePage.keyboard.press('Space')
    await expect(readerSlide1Toggle).toHaveAttribute('aria-expanded', 'true')
    await expect(colleaguePage.getByTestId('pres-slide-notes-1')).toContainText(
      'Establish default-deny East-West policy',
    )
    await colleaguePage.keyboard.press('Space')
    await expect(readerSlide1Toggle).toHaveAttribute('aria-expanded', 'false')

    // Search within outline by speaker notes keyword ("Suricata") -> filters to Slide 2 and auto-expands matching notes!
    const outlineSearch = colleaguePage.getByTestId('pres-outline-search-input')
    await outlineSearch.focus()
    await colleaguePage.keyboard.type('Suricata')
    await expect(colleaguePage.getByTestId('pres-outline-search-status')).toContainText(
      'Showing 1 of 3 slides',
    )
    await expect(colleaguePage.getByTestId('pres-slide-1')).toHaveCount(0)
    await expect(colleaguePage.getByTestId('pres-slide-2')).toBeVisible()
    await expect(colleaguePage.getByTestId('pres-slide-notes-2')).toContainText(
      'Correlate Zeek flow telemetry with Suricata EVE alerts.',
    )

    // Clear search via keyboard (`Tab` to Clear button + `Enter`) -> all 3 slides restored
    await colleaguePage.getByTestId('pres-outline-search-clear').focus()
    await colleaguePage.keyboard.press('Enter')
    await expect(colleaguePage.getByTestId('pres-slide-1')).toBeVisible()
    await expect(colleaguePage.getByTestId('pres-slide-2')).toBeVisible()
    await expect(colleaguePage.getByTestId('pres-slide-3')).toBeVisible()

    // Download PPTX & Download PDF and assert exact byte-for-byte integrity! (c1, c3)
    const [pptxV1Download] = await Promise.all([
      colleaguePage.waitForEvent('download'),
      colleaguePage.getByTestId('pres-download-pptx-btn').click(),
    ])
    expect(pptxV1Download.suggestedFilename()).toBe('ngfw-poc-v1.pptx')
    const downloadedPptxV1 = await fs.readFile((await pptxV1Download.path())!)
    expect(downloadedPptxV1.equals(deckV1Buffer)).toBe(true)

    const [pdfDownload] = await Promise.all([
      colleaguePage.waitForEvent('download'),
      colleaguePage.getByTestId('pres-download-pdf-btn').click(),
    ])
    expect(pdfDownload.suggestedFilename()).toBe('ngfw-poc-v1-handout.pdf')
    const downloadedPdf = await fs.readFile((await pdfDownload.path())!)
    expect(downloadedPdf.equals(pdfRenditionBuffer)).toBe(true)

    // Reader view with expanded notes also passes WCAG A/AA in both themes
    await colleaguePage.getByTestId('pres-outline-expand-all-btn').click()
    await assertAccessibleInBothThemes(colleaguePage)
    expect(colleagueExternal).toEqual([])

    // 7. User OUTSIDE audience (`outsider` in `globex` tenant) cannot find or open the presentation (c1, Invariant 16)
    const outsiderCtx = await browser.newContext()
    const outsiderPage = await outsiderCtx.newPage()
    await signInViaUi(outsiderPage, OUTSIDER_LOGIN, USER_PASS)
    await outsiderPage.goto('/knowledge?q=NGFW+Zero+Trust+POC+Briefing')
    await expect(outsiderPage.getByTestId(`kc-card-${presEntryId}`)).toHaveCount(0)
    await outsiderPage.goto(`/knowledge/${presEntryId}`)
    await expect(outsiderPage.getByTestId('kc-entry-not-found')).toBeVisible()
    await outsiderCtx.close()

    // 8. Author replaces deck -> publishes v2 -> earlier v1 stays listed in Versions AND remains downloadable! (c3)
    await page.getByTestId('workspace-edit-btn').click()
    await expect(page).toHaveURL(new RegExp(`/knowledge/${presEntryId}/edit$`))

    await page
      .getByTestId('pres-deck-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
      .setInputFiles({
        name: 'ngfw-poc-v2.pptx',
        mimeType: PPTX_MIME,
        buffer: deckV2Buffer,
      })

    await expect(page.getByTestId('pres-deck-attached')).toContainText('ngfw-poc-v2.pptx')
    await expect(page.getByTestId('pres-deck-slides-chip')).toHaveText('4 slides')
    await expect(page.getByTestId('pres-deck-version-notice')).toContainText('v2')
    await expect(page.getByTestId('pres-slide-title-4')).toHaveText(
      'Post-Incident Evidence Verification',
    )

    await page
      .getByTestId('workspace-change-note-input')
      .fill('v2 deck with post-incident evidence slide')
    await page.getByTestId('workspace-publish-btn').click()

    await expect(page).toHaveURL(new RegExp(`/knowledge/${presEntryId}$`))
    await expect(page.getByTestId('entry-version-badge')).toContainText('v2')
    await expect(page.getByTestId('pres-reader-slide-count')).toHaveText('4 slides')

    // Both v1 and v2 are listed in Versions!
    const versionsPanel = page.getByTestId('workspace-versions-panel')
    await expect(versionsPanel).toContainText('v1')
    await expect(versionsPanel).toContainText('v2')
    await expect(page.getByTestId('workspace-version-item-1')).toBeVisible()
    await expect(page.getByTestId('workspace-version-item-2')).toBeVisible()

    // Audience colleague reloads, verifies v2 (4 slides) AND switches to v1 in Versions to download the earlier v1 deck!
    await colleaguePage.reload()
    await expect(colleaguePage.getByTestId('pres-reader-version')).toHaveText('v2')
    await expect(colleaguePage.getByTestId('pres-reader-slide-count')).toHaveText('4 slides')

    const [pptxV2Download] = await Promise.all([
      colleaguePage.waitForEvent('download'),
      colleaguePage.getByTestId('pres-download-pptx-btn').click(),
    ])
    expect(pptxV2Download.suggestedFilename()).toBe('ngfw-poc-v2.pptx')
    const downloadedPptxV2 = await fs.readFile((await pptxV2Download.path())!)
    expect(downloadedPptxV2.equals(deckV2Buffer)).toBe(true)

    // Switch to historical v1 -> shows 3 slides and downloads earlier v1 .pptx deck!
    await colleaguePage.getByTestId('workspace-version-item-1').locator('button').click()
    await expect(colleaguePage.getByTestId('pres-reader-version')).toHaveText('v1')
    await expect(colleaguePage.getByTestId('pres-reader-slide-count')).toHaveText('3 slides')
    await expect(colleaguePage.getByTestId('pres-slide-4')).toHaveCount(0)

    const [historicalV1Download] = await Promise.all([
      colleaguePage.waitForEvent('download'),
      colleaguePage.getByTestId('pres-download-pptx-btn').click(),
    ])
    expect(historicalV1Download.suggestedFilename()).toBe('ngfw-poc-v1.pptx')
    const downloadedHistoricalV1 = await fs.readFile((await historicalV1Download.path())!)
    expect(downloadedHistoricalV1.equals(deckV1Buffer)).toBe(true)

    await colleagueCtx.close()
    expect(external).toEqual([])
  })
})
