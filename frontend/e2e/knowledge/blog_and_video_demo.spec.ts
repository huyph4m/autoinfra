import fs from 'node:fs/promises'
import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const AUTHOR_LOGIN = 'author'
const OUTSIDER_LOGIN = 'outsider'
const USER_PASS = 'Another-Strong-Pass-7'

/** Deterministic 977-byte 64x64 1.2s VP8 WebM video with Cues seek index (zero runtime tool dependency). */
const VALID_WEBM_BASE64 =
  'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwH/////////EU2bdKtNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHLTbuMU6uEElTDZ1OsggEY7AEAAAAAAABoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmpSrXsYMPQkBNgIxMYXZmNjMuMS4xMDJXQYxMYXZmNjMuMS4xMDIWVK5ryK4BAAAAAAAAP9eBAXPFiAa9mJyafUranIEAIrWcg3VuZIiBAIaFVl9WUDiDgQEj44OEBfXhAOCQsIFAuoFAmoECVbCEVbmBARJUw2fWc3OfY8CAZ8iZRaOHRU5DT0RFUkSHjExhdmY2My4xLjEwMnNzsWPAi2PFiAa9mJyafUraZ8igRaOHRU5DT0RFUkSHk0xhdmM2My4xLjEwMiBsaWJ2cHgfQ7Z1QgfngQCjwIEAAIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEAZADRAQABEBAAGAAYWC/0AAiOgACjwIEAyIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEBLADRAQABEBAAGAAYWC/0AAiOgACjwIEBkIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEB9ADRAQABEBAAGAAYWC/0AAiOgACjwIECWIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloECvADRAQABEBAAGAAYWC/0AAiOgACjwIEDIIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEDhADRAQABEBAAGAAYWC/0AAiOgACjwIED6IBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQAfQ7Z1nOeCBEyjloEAAADRAQABEBAAGAAYWC/0AAiOgAA='

/** Valid 1x1 RGB PNG image (67 bytes, passes PNG magic-byte content sniffing). */
const VALID_PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC'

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
      display_name: 'Riley Reader',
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

async function currentBlogBlockIds(page: Page): Promise<string[]> {
  return page
    .locator('[data-testid^="blog-block-blk_"]')
    .evaluateAll((els) => els.map((el) => (el as HTMLElement).dataset.blockId ?? ''))
}

test.describe('T84 Blog Block Editor/Reader & Video Demo Chapter Editor/Reader (c1–c7)', () => {
  test('creates a blog with text, uploaded video, external video, document & image blocks, verifies Markdown toolbar & XSS safety, upload precheck/progress/cancel/retry/refusal, pointer & keyboard reorder, audience scope, and v2 republish (T84 c1, c2, c3, c4, c6, c7)', async ({
    browser,
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const adminAuth = await bearerTokenFor(request, ADMIN_LOGIN, ADMIN_PASS)
    const colleague = await ensureColleagueViewer(
      request,
      adminAuth.token,
      `t84_reader_${Date.now()}`,
    )

    const webmBuffer = Buffer.from(VALID_WEBM_BASE64, 'base64')
    const pngBuffer = Buffer.from(VALID_PNG_BASE64, 'base64')
    const pdfBuffer = Buffer.from(
      '%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n% Tuning reference payload\n%%EOF\n',
      'utf-8',
    )

    // 1. Sign in as author and create a new Blog draft from `+ New -> Blog`
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto('/knowledge')
    await expect(page.getByTestId('knowledge-library-view')).toBeVisible()

    await page.getByTestId('split-toggle').click()
    await page.getByTestId('split-item-blog').click()

    await expect(page).toHaveURL(/\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/)
    const blogEntryId = /\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/.exec(page.url())![1]!
    await expect(page.getByTestId('blog-block-editor')).toBeVisible()

    // Upload optional cover image
    await page
      .getByTestId('blog-cover-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
      .setInputFiles({
        name: 'cover-banner.png',
        mimeType: 'image/png',
        buffer: pngBuffer,
      })
    await expect(page.getByTestId('blog-cover-attached')).toContainText('cover-banner.png')

    // 2. Add Text block (blk_1) -> test ALL 7 Markdown toolbar buttons + hostile Markdown safety (c2)
    await page.getByTestId('blog-add-text-btn').click()
    await expect(page.getByTestId('blog-block-blk_1')).toBeVisible()

    await page.getByTestId('blog-md-heading-blk_1').click()
    await page.getByTestId('blog-md-bold-blk_1').click()
    await page.getByTestId('blog-md-italic-blk_1').click()
    await page.getByTestId('blog-md-list-blk_1').click()
    await page.getByTestId('blog-md-link-blk_1').click()
    await page.getByTestId('blog-md-code-blk_1').click()
    await page.getByTestId('blog-md-quote-blk_1').click()

    const toolbarText = await page.getByTestId('blog-text-input-blk_1').inputValue()
    expect(toolbarText).toContain('## ')
    expect(toolbarText).toContain('**')
    expect(toolbarText).toContain('*')
    expect(toolbarText).toContain('- ')
    expect(toolbarText).toContain('[')
    expect(toolbarText).toContain('`')
    expect(toolbarText).toContain('> ')

    // Replace with clean Markdown + hostile XSS attempts (<script>, javascript:, onerror)
    const hostileArticleMd = [
      '## IPS Threshold Tuning Methodology',
      '',
      'Apply **baseline** capture, *gradual* alert promotion, and `drop` rules:',
      '',
      '- Monitor East-West traffic',
      '- Review [RFC Documentation](https://docs.example.org/ips-guide)',
      '',
      '> Never disable signature verification in production.',
      '',
      '<script>window.__t84BlogXss = true</script>',
      '[Malicious JS Link](javascript:window.__t84BlogXss=true)',
      '<img src="https://evil.invalid/xss.png" onerror="window.__t84BlogXss=true">',
    ].join('\n')

    await page.getByTestId('blog-text-input-blk_1').fill(hostileArticleMd)
    const livePreview = page.getByTestId('blog-text-preview-blk_1')
    await expect(livePreview.locator('h2')).toHaveText('IPS Threshold Tuning Methodology')
    await expect(livePreview.locator('strong').first()).toHaveText('baseline')
    await expect(livePreview.locator('em')).toHaveText('gradual')
    await expect(livePreview.locator('code')).toHaveText('drop')
    await expect(livePreview.locator('blockquote')).toContainText(
      'Never disable signature verification',
    )
    await expect(livePreview.locator('script')).toHaveCount(0)
    await expect(livePreview.locator('a[href^="javascript:"]')).toHaveCount(0)
    await expect(livePreview.locator('img')).toHaveCount(0)
    expect(await page.evaluate(() => (window as unknown as Record<string, unknown>).__t84BlogXss)).toBeUndefined()

    // 3. Add Uploaded Video block (blk_2) -> test progress bar, Cancel, and Retry (c1, c3)
    await page.getByTestId('blog-add-video-btn').click()
    await expect(page.getByTestId('blog-block-blk_2')).toBeVisible()

    // Hold `/complete` on first attempt so progress bar (99%) + Cancel + Retry are exercised deterministically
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

    const videoDropInput = page
      .getByTestId('blog-video-blk_2-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
    await videoDropInput.setInputFiles({
      name: 'ips-tuning-walkthrough.webm',
      mimeType: 'video/webm',
      buffer: webmBuffer,
    })

    // Assert upload progress bar is visible mid-upload, then cancel it
    await expect(page.getByTestId('blog-video-blk_2-progress')).toBeVisible()
    await expect(
      page.getByTestId('blog-video-blk_2-progress').getByRole('progressbar'),
    ).toBeVisible()
    await page.getByTestId('blog-video-blk_2-cancel-btn').click()
    holdCompleteOnce = false
    releaseCompleteGate?.()

    await expect(page.getByTestId('blog-video-blk_2-cancelled')).toBeVisible()
    await expect(page.getByTestId('blog-video-blk_2-retry-btn')).toBeVisible()

    // Unroute and click Retry -> upload completes and attaches verified video!
    await page.unroute('**/api/v1/knowledge/uploads/*/complete')
    await page.getByTestId('blog-video-blk_2-retry-btn').click()
    await expect(page.getByTestId('blog-video-attached-blk_2')).toContainText(
      'ips-tuning-walkthrough.webm',
    )
    await page.getByTestId('blog-video-caption-input-blk_2').fill('Recorded IPS packet capture')

    // 4. Add External-Link Video block (blk_3) (c1)
    await page.getByTestId('blog-add-video-btn').click()
    await expect(page.getByTestId('blog-block-blk_3')).toBeVisible()
    await page.getByTestId('blog-video-mode-link-blk_3').click()
    await page
      .getByTestId('blog-video-url-input-blk_3')
      .fill('https://videos.example.org/ngfw-deep-dive')
    await page.getByTestId('blog-video-caption-input-blk_3').fill('External deep-dive stream')

    // 5. Add Document block (blk_4) -> test pre-upload size limit check (0 bytes sent!), server refusal reason, then valid PDF (c1, c3, c4)
    await page.getByTestId('blog-add-document-btn').click()
    await expect(page.getByTestId('blog-block-blk_4')).toBeVisible()

    // 5a. Over-limit precheck before sending a single byte!
    let uploadRequestsCount = 0
    const countUploadsListener = (req: { url: () => string; method: () => string }) => {
      if (req.method() === 'POST' && req.url().includes('/uploads')) {
        uploadRequestsCount += 1
      }
    }
    page.on('request', countUploadsListener)
    await page.evaluate(() => {
      window.__CYBERRANGE_KNOWLEDGE_LIMITS__ = { maxDocumentBytes: 1024 }
    })

    const docDropInput = page
      .getByTestId('blog-doc-blk_4-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
    await docDropInput.setInputFiles({
      name: 'oversize-guide.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.alloc(2048, 0x41),
    })

    await expect(page.getByTestId('blog-doc-blk_4-limit-error')).toBeVisible()
    await expect(page.getByTestId('blog-doc-blk_4-limit-error')).toContainText('1.0 KB')
    await expect(page.getByTestId('blog-doc-blk_4-limit-code')).toHaveText('upload_too_large')
    expect(uploadRequestsCount).toBe(0)

    await page.evaluate(() => {
      delete window.__CYBERRANGE_KNOWLEDGE_LIMITS__
    })
    page.off('request', countUploadsListener)

    // 5b. Disguised HTML pretending to be application/pdf -> server sniffs bytes & refuses with `type_not_allowed` reason!
    await docDropInput.setInputFiles({
      name: 'disguised-script.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.from('<!doctype html><html><script>alert(1)</script></html>', 'utf-8'),
    })
    await expect(page.getByTestId('blog-doc-blk_4-server-error')).toBeVisible()
    await expect(page.getByTestId('blog-doc-blk_4-server-error')).toContainText(
      'not the declared type or is not allowed',
    )
    await expect(page.getByTestId('blog-doc-blk_4-server-error-code')).toHaveText(
      'type_not_allowed',
    )

    // 5c. Upload valid PDF document
    await docDropInput.setInputFiles({
      name: 'ips-tuning-guide.pdf',
      mimeType: 'application/pdf',
      buffer: pdfBuffer,
    })
    await expect(page.getByTestId('blog-document-attached-blk_4')).toContainText(
      'ips-tuning-guide.pdf',
    )
    await page.getByTestId('blog-doc-title-input-blk_4').fill('IPS Tuning Checklist PDF')

    // 6. Add Image block (blk_5) with alt text & caption
    await page.getByTestId('blog-add-image-btn').click()
    await expect(page.getByTestId('blog-block-blk_5')).toBeVisible()
    await page
      .getByTestId('blog-img-blk_5-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
      .setInputFiles({
        name: 'east-west-diagram.png',
        mimeType: 'image/png',
        buffer: pngBuffer,
      })
    await expect(page.getByTestId('blog-image-attached-blk_5')).toContainText(
      'east-west-diagram.png',
    )
    await page
      .getByTestId('blog-img-alt-input-blk_5')
      .fill('East-West VLAN segmentation topology')
    await page.getByTestId('blog-img-caption-input-blk_5').fill('Figure 1: Sensor placement')

    // Initial order: [blk_1, blk_2, blk_3, blk_4, blk_5]
    expect(await currentBlogBlockIds(page)).toEqual(['blk_1', 'blk_2', 'blk_3', 'blk_4', 'blk_5'])

    // 7. Reorder blocks by KEYBOARD (`Move up` button via keyboard focus + Enter) AND by POINTER (HTML5 DragEvent) (c1)
    await page.getByTestId('blog-block-up-blk_4').focus()
    await page.keyboard.press('Enter')
    expect(await currentBlogBlockIds(page)).toEqual(['blk_1', 'blk_2', 'blk_4', 'blk_3', 'blk_5'])

    // Pointer drag `blk_4` from index 2 up to index 1 (onto `blk_2`)
    const dataTransfer = await page.evaluateHandle(() => new DataTransfer())
    await page.getByTestId('blog-block-drag-blk_4').dispatchEvent('dragstart', { dataTransfer })
    await page.getByTestId('blog-block-blk_2').dispatchEvent('dragover', { dataTransfer })
    await page.getByTestId('blog-block-blk_2').dispatchEvent('drop', { dataTransfer })
    await page.getByTestId('blog-block-drag-blk_4').dispatchEvent('dragend', { dataTransfer })

    expect(await currentBlogBlockIds(page)).toEqual(['blk_1', 'blk_4', 'blk_2', 'blk_3', 'blk_5'])

    // Accessibility & programmatic labels check on full populated Blog Block Editor in BOTH light & dark themes! (c7)
    await assertEveryFormControlProgrammaticallyLabeled(page)
    await assertAccessibleInBothThemes(page)

    // 8. Fill Details & Sharing (tenant audience), Save draft, Preview, and Publish v1 (c1)
    await page.getByTestId('workspace-title-input').fill('Tuning IPS Thresholds in Cyber Ranges')
    await page
      .getByTestId('workspace-summary-input')
      .fill('Step-by-step IPS threshold tuning with packet captures and reference checklist.')
    await page.getByTestId('workspace-change-note-input').fill('Initial v1 blog release')

    await page.getByTestId('workspace-audience-select').selectOption('tenant')
    await page.getByTestId('workspace-right-select').selectOption('view')
    await page.getByTestId('workspace-save-sharing-btn').click()

    await page.getByTestId('workspace-save-draft-btn').click()
    await expect(page.getByTestId('entry-dirty-indicator')).toHaveCount(0)

    // Preview in workspace before publishing
    await page.getByTestId('workspace-preview-btn').click()
    await expect(page.getByTestId('blog-article-reader')).toBeVisible()
    await expect(page.getByTestId('blog-reading-time')).toContainText('min read')
    await expect(page.getByTestId('blog-cover-image')).toBeVisible()
    await expect(page.getByTestId('blog-doc-name-blk_4')).toHaveText('ips-tuning-guide.pdf')

    // Verify block order in Preview matches reordered sequence: blk_1, blk_4, blk_2, blk_3, blk_5
    const previewBlockIds = await page
      .locator('[data-testid^="blog-reader-block-"]')
      .evaluateAll((els) => els.map((el) => el.getAttribute('data-testid') ?? ''))
    expect(previewBlockIds).toEqual([
      'blog-reader-block-blk_1',
      'blog-reader-block-blk_4',
      'blog-reader-block-blk_2',
      'blog-reader-block-blk_3',
      'blog-reader-block-blk_5',
    ])

    // Publish v1!
    await page.getByTestId('workspace-publish-btn').click()
    await expect(page).toHaveURL(new RegExp(`/knowledge/${blogEntryId}$`))
    await expect(page.getByTestId('entry-status-badge')).toContainText('Published')
    await expect(page.getByTestId('entry-version-badge')).toContainText('v1')
    await assertAccessibleInBothThemes(page)

    // 9. Reader INSIDE audience (`colleague` in `acme` tenant) finds & reads the blog and downloads the document (c1, c4)
    const colleagueCtx = await browser.newContext()
    const colleaguePage = await colleagueCtx.newPage()
    const colleagueExternal = trackExternalRequests(colleaguePage)
    await signInViaUi(colleaguePage, colleague.login, USER_PASS)
    await colleaguePage.goto('/knowledge')
    await colleaguePage.getByTestId('tab-blog').click()
    await expect(colleaguePage.getByTestId(`kc-card-${blogEntryId}`)).toBeVisible()
    await colleaguePage.getByTestId(`kc-card-read-${blogEntryId}`).click()

    await expect(colleaguePage.getByTestId('blog-article-reader')).toBeVisible()
    await expect(colleaguePage.getByTestId('workspace-edit-btn')).toHaveCount(0)
    await expect(colleaguePage.getByTestId('blog-cover-image')).toBeVisible()
    await expect(colleaguePage.getByTestId('blog-reading-time')).toContainText('min read')

    // Hostile Markdown remains completely inert for reader
    await expect(
      colleaguePage.getByTestId('blog-reader-text-blk_1').locator('script'),
    ).toHaveCount(0)
    await expect(
      colleaguePage.getByTestId('blog-reader-text-blk_1').locator('a[href^="javascript:"]'),
    ).toHaveCount(0)

    // Uploaded video player + External video link + Image block are rendered
    await expect(colleaguePage.getByTestId('blog-reader-video-player-blk_2')).toBeVisible()
    await expect(colleaguePage.getByTestId('blog-reader-video-open-blk_3')).toHaveAttribute(
      'href',
      'https://videos.example.org/ngfw-deep-dive',
    )
    await expect(colleaguePage.getByTestId('blog-reader-image-el-blk_5')).toHaveAttribute(
      'alt',
      'East-West VLAN segmentation topology',
    )

    // Document block shows name, type, size, checksum status and Download; NEVER rendered inline (c4)
    await expect(colleaguePage.getByTestId('blog-doc-name-blk_4')).toHaveText(
      'ips-tuning-guide.pdf',
    )
    await expect(colleaguePage.getByTestId('blog-doc-type-blk_4')).toHaveText('application/pdf')
    await expect(colleaguePage.getByTestId('blog-doc-size-blk_4')).toContainText('B')
    await expect(colleaguePage.getByTestId('blog-doc-checksum-blk_4')).toContainText(
      'SHA-256 verified',
    )
    await expect(
      colleaguePage.getByTestId('blog-article-reader').locator('iframe, embed, object'),
    ).toHaveCount(0)

    const [docDownload] = await Promise.all([
      colleaguePage.waitForEvent('download'),
      colleaguePage.getByTestId('blog-doc-download-blk_4').click(),
    ])
    const downloadedDocBytes = await fs.readFile((await docDownload.path())!)
    expect(downloadedDocBytes.equals(pdfBuffer)).toBe(true)
    expect(colleagueExternal).toEqual([])
    await colleagueCtx.close()

    // 10. User OUTSIDE audience (`outsider` in another tenant) cannot find the blog in list/search or by direct URL (c1, Invariant 16)
    const outsiderCtx = await browser.newContext()
    const outsiderPage = await outsiderCtx.newPage()
    await signInViaUi(outsiderPage, OUTSIDER_LOGIN, USER_PASS)
    await outsiderPage.goto('/knowledge?q=Tuning+IPS+Thresholds')
    await expect(outsiderPage.getByTestId(`kc-card-${blogEntryId}`)).toHaveCount(0)
    await outsiderPage.goto(`/knowledge/${blogEntryId}`)
    await expect(outsiderPage.getByTestId('kc-entry-not-found')).toBeVisible()
    await outsiderCtx.close()

    // 11. Edit published v1 blog and publish again -> creates v2 listed in Versions! (c6)
    await page.getByTestId('workspace-edit-btn').click()
    await expect(page).toHaveURL(new RegExp(`/knowledge/${blogEntryId}/edit$`))
    await page
      .getByTestId('blog-text-input-blk_1')
      .fill('## IPS Threshold Tuning Methodology (v2 Updated)\n\nAdded canary threshold metrics.')
    await page.getByTestId('workspace-change-note-input').fill('Added v2 canary metrics')
    await page.getByTestId('workspace-publish-btn').click()

    await expect(page).toHaveURL(new RegExp(`/knowledge/${blogEntryId}$`))
    await expect(page.getByTestId('entry-version-badge')).toContainText('v2')
    const versionsPanel = page.getByTestId('workspace-versions-panel')
    await expect(versionsPanel).toContainText('v1')
    await expect(versionsPanel).toContainText('v2')
    await expect(page.getByTestId('blog-reader-text-blk_1')).toContainText('v2 Updated')

    expect(external).toEqual([])
  })

  test('creates video_demo entries from both uploaded video and external link with poster & chapters, refuses out-of-order timestamps, seeks player by chapter, and works by keyboard alone with full WCAG A/AA compliance (T84 c5, c7)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const webmBuffer = Buffer.from(VALID_WEBM_BASE64, 'base64')
    const pngBuffer = Buffer.from(VALID_PNG_BASE64, 'base64')

    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto('/knowledge')
    await expect(page.getByTestId('knowledge-library-view')).toBeVisible()

    // 1. Create Video Demo #1 from an UPLOADED video + poster + chapters (c5)
    await page.getByTestId('split-toggle').click()
    await page.getByTestId('split-item-video_demo').click()

    await expect(page).toHaveURL(/\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/)
    const uploadedVdId = /\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/.exec(page.url())![1]!
    await expect(page.getByTestId('video-demo-editor')).toBeVisible()

    // Upload WebM video
    await page
      .getByTestId('vd-video-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
      .setInputFiles({
        name: 'edr-walkthrough.webm',
        mimeType: 'video/webm',
        buffer: webmBuffer,
      })
    await expect(page.getByTestId('vd-uploaded-video-summary')).toContainText(
      'edr-walkthrough.webm',
    )

    // Upload Poster PNG
    await page
      .getByTestId('vd-poster-dropzone-host')
      .locator('[data-testid="dropzone-input"]')
      .setInputFiles({
        name: 'edr-poster.png',
        mimeType: 'image/png',
        buffer: pngBuffer,
      })
    await expect(page.getByTestId('vd-poster-attached')).toContainText('edr-poster.png')

    // Add chapters in increasing order (`0:00`, `0:01`) and verify out-of-order timestamp is refused! (c5)
    await page.getByTestId('vd-chapter-timestamp-input').fill('0:00')
    await page.getByTestId('vd-chapter-title-input').fill('Host Telemetry Baseline')
    await page.getByTestId('vd-add-chapter-btn').click()

    await page.getByTestId('vd-chapter-timestamp-input').fill('0:01')
    await page.getByTestId('vd-chapter-title-input').fill('Containment Rule Trigger')
    await page.getByTestId('vd-add-chapter-btn').click()

    await expect(page.getByTestId('vd-chapter-row-0')).toBeVisible()
    await expect(page.getByTestId('vd-chapter-row-1')).toBeVisible()

    // Attempt out-of-order timestamp (`0:00` after `0:01`) -> refused with `chapters_not_increasing`!
    await page.getByTestId('vd-chapter-timestamp-input').fill('0:00')
    await page.getByTestId('vd-chapter-title-input').fill('Out Of Order Chapter')
    await page.getByTestId('vd-add-chapter-btn').click()

    await expect(page.getByTestId('vd-chapter-error')).toBeVisible()
    await expect(page.getByTestId('vd-chapter-error-code')).toHaveText('chapters_not_increasing')
    await expect(page.getByTestId('vd-chapter-row-2')).toHaveCount(0)

    // Clear the rejected add-chapter inputs and also verify editing row 1 to `0:00` is refused!
    await page.getByTestId('vd-chapter-timestamp-input').fill('')
    await page.getByTestId('vd-chapter-title-input').fill('')
    await page.getByTestId('vd-chapter-row-timestamp-1').fill('0:00')
    await page.getByTestId('vd-chapter-row-timestamp-1').press('Enter')
    await expect(page.getByTestId('vd-chapter-error-code')).toHaveText('chapters_not_increasing')
    await expect(page.getByTestId('vd-chapter-row-timestamp-1')).toHaveValue('0:01')

    // Add Markdown description & verify WCAG + programmatic labels on Video Demo Editor in both themes! (c7)
    await page
      .getByTestId('vd-description-input')
      .fill('## EDR Demo Notes\n\nWalkthrough of **process isolation** and containment.')
    await expect(page.getByTestId('vd-description-preview').locator('h2')).toHaveText(
      'EDR Demo Notes',
    )

    await page.getByTestId('workspace-title-input').fill('EDR Containment Video Walkthrough')
    await assertEveryFormControlProgrammaticallyLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Publish Video Demo #1
    await page.getByTestId('workspace-publish-btn').click()
    await expect(page).toHaveURL(new RegExp(`/knowledge/${uploadedVdId}$`))
    await expect(page.getByTestId('video-demo-reader')).toBeVisible()
    await expect(page.getByTestId('vd-reader-player')).toBeVisible()
    await expect(page.getByTestId('vd-reader-player')).toHaveAttribute('poster', /^blob:/)
    await assertAccessibleInBothThemes(page)

    // Wait for HTML5 video metadata to load, then seek to Chapter 2 (`0:01`) via chapter button BY KEYBOARD (`focus` + `Enter`)! (c5, c7)
    await page.waitForFunction(() => {
      const v = document.querySelector<HTMLVideoElement>('[data-testid="vd-reader-player"]')
      return Boolean(v && v.readyState >= 1 && v.duration > 1)
    })

    await page.getByTestId('vd-chapter-seek-1').focus()
    await page.keyboard.press('Enter')

    await expect
      .poll(async () =>
        page.evaluate(() => {
          const v = document.querySelector<HTMLVideoElement>('[data-testid="vd-reader-player"]')
          return v ? v.currentTime : 0
        }),
      )
      .toBeGreaterThanOrEqual(0.9)
    await expect(page.getByTestId('vd-active-chapter')).toContainText(
      '0:01 — Containment Rule Trigger',
    )

    // 2. Create Video Demo #2 from an EXTERNAL LINK + chapters BY KEYBOARD ALONE! (c5, c7)
    const tabToTestId = async (targetTestId: string, maxTabs = 45) => {
      for (let i = 0; i < maxTabs; i += 1) {
        const activeId = await page.evaluate(
          () => (document.activeElement as HTMLElement | null)?.dataset?.testid ?? '',
        )
        if (activeId === targetTestId) return
        await page.keyboard.press('Tab')
      }
      const finalId = await page.evaluate(
        () => (document.activeElement as HTMLElement | null)?.dataset?.testid ?? '',
      )
      expect(finalId).toBe(targetTestId)
    }

    await page.goto('/knowledge')
    await expect(page.getByTestId('knowledge-library-view')).toBeVisible()
    await page.getByTestId('split-toggle').focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('split-item-video_demo')).toBeVisible()
    await page.getByTestId('split-item-video_demo').focus()
    await page.keyboard.press('Enter')

    await expect(page).toHaveURL(/\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/)
    const linkedVdId = /\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/.exec(page.url())![1]!

    // Switch to External link mode via keyboard, enter URL, add two chapters via keyboard, write description, edit title, and publish!
    await page.getByTestId('vd-mode-link').focus()
    await page.keyboard.press('Enter')
    await tabToTestId('vd-video-url-input')
    await page.keyboard.type('https://videos.example.org/siem-triage-session')

    await tabToTestId('vd-chapter-timestamp-input')
    await page.keyboard.type('0:00')
    await tabToTestId('vd-chapter-title-input')
    await page.keyboard.type('Log Ingestion')
    await page.keyboard.press('Enter')

    await page.getByTestId('vd-chapter-timestamp-input').focus()
    await page.keyboard.type('2:15')
    await tabToTestId('vd-chapter-title-input')
    await page.keyboard.type('Correlation Rule Alert')
    await page.keyboard.press('Enter')

    await tabToTestId('vd-description-input')
    await page.keyboard.type('External SIEM triage recording with chapter markers.')

    await page.getByTestId('workspace-title-input').focus()
    await page.keyboard.press('ControlOrMeta+A')
    await page.keyboard.type('SIEM Triage External Video Demo')

    await page.getByTestId('workspace-publish-btn').focus()
    await page.keyboard.press('Enter')

    await expect(page).toHaveURL(new RegExp(`/knowledge/${linkedVdId}$`))
    await expect(page.getByTestId('vd-reader-external-card')).toBeVisible()
    await expect(page.getByTestId('vd-reader-external-open')).toHaveAttribute(
      'href',
      'https://videos.example.org/siem-triage-session',
    )
    await expect(page.getByTestId('vd-chapter-seek-1')).toContainText('2:15')
    await assertAccessibleInBothThemes(page)

    expect(external).toEqual([])
  })
})
